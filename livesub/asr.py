"""Speech recognition engines. Each turns one speech segment into timed subtitle lines."""
from __future__ import annotations

import asyncio
import ctypes
import io
import logging
import os
import re
import shutil
import sys
import threading
import time
import wave
import zlib
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import aiohttp
import numpy as np

from . import cli, prompts
from .api import EngineError, Tolerant, Usage, auth, need_key, request
from .config import CLIS, MODELS_DIR, Config
from .listen import CAREFUL, ENDLESS, Listener, doubtful, listens
from .mirrors import WHISPER, fetch, hugging_face
from .plamo import PLAMO, SPACE, growing
from .segmenter import RATE, Segment
from .sound import SUFFIX, heard_in, plain
from .terms import Terms
from .text import Line, drop_loops, group_words, is_junk, longest_pause, place, split_text, squash_repeats, tighten, time_lines, tongue, too_fast, weight

log = logging.getLogger("livesub.asr")
STUCK = 10  # words that never come twice in a hurry. Cheers send it into a loop that took up to seven seconds of a live stream
ROOM = 700  # MB of the graphics card that have to be free all the time. With less, every piece may take a quarter of a minute
SPARED = 1700  # MB that should be free at the start: other programs come and go, and a game takes 1000
SLOW = 0.22  # seconds that a letter takes at most, in the middle of what is said

MUCH, ROUGH = 1 / 3, 60.0  # the part of a recording, and the seconds, that are hard to make out before all of it is heard with care

SHORT_CODES = {"jpn": "ja", "eng": "en", "kor": "ko", "zho": "zh", "cmn": "zh", "fra": "fr", "deu": "de", "spa": "es", "rus": "ru", "por": "pt",
               "ita": "it", "tha": "th", "vie": "vi", "ind": "id", "ara": "ar", "hin": "hi", "tur": "tr", "ukr": "uk", "pol": "pl", "nld": "nl"}

LOCAL_MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3", "distil-large-v3.5"]


def to_pcm(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def to_wav(audio: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(to_pcm(audio))
    return buf.getvalue()


def upload(fields: dict, audio: bytes, name: str = "speech.wav", kind: str = "audio/wav"):
    """Makes the form that carries a piece of speech, once per attempt. A list becomes a repeated field."""
    def form():
        data = aiohttp.FormData()
        for k, v in fields.items():
            for item in v if isinstance(v, list) else [v]:
                data.add_field(k, item)
        data.add_field("file", audio, filename=name, content_type=kind)
        return data

    return form


def to_lines(words: list[tuple[float, float, str]], lang: str, seg: Segment) -> list[Line]:
    """Lines from words with their times. Where no voice was detected, what looks like an invention is one."""
    lines = tighten(group_words(words, lang), seg)
    for line in lines:
        line.text = squash_repeats(line.text)
        if re.search("[ぁ-ゖァ-ヺ]", line.text):  # a song may change its language halfway
            line.lang = "ja"
    return drop_loops([x for x in lines if not is_junk(x.text, voice := seg.voiced(x.start, x.end) >= 0.4, voice)])


def recites(text: str, words: list[str]) -> bool:
    """Whether this is only the list of words the model was given to listen for, which music can bring it to read out."""
    said = [w for w in words if w in text]
    return len(said) >= 5 and sum(map(len, said)) > 0.6 * len(re.sub(r"\W", "", text))


def reads_out(text: str, words: list[str], prompt: str) -> bool:
    """Whether music brought Whisper to write down what it was told beforehand: names in the order of the list together with the
    sentence that shows it the style. Either of them alone may well be said."""
    text, sentences = re.sub(r"\s", "", text), [x for x in re.split("(?<=[。！!？?])", re.sub(r"\s", "", prompt)) if len(x) >= 5]
    return any(x in text for x in sentences) and any(re.sub(r"\s", "", f"{a}、{b}") in text for a, b in zip(words, words[1:]))


def put_in(text: str, names: list[str], channel: str) -> list[str]:
    """Which of the names that Whisper was told beforehand it may have written without anybody saying them, as it does where people
    cheer or music plays: that of the channel in any place, the others where there is nothing else."""
    there = rest = plain(text)
    told = sorted({plain(x) for x in (*names, channel)} - {""}, key=len, reverse=True)
    for x in told:
        rest = rest.replace(x, "")
    if there and not re.sub(SUFFIX, "", rest):
        return [x for x in told if x in there]
    return [x] if (x := plain(channel)) and x in there else []


MOST_LAID = 430  # tokens of a text that the model takes at once
MOST_FITTED = 120  # the same where many texts are compared


def written_in(text: str) -> str:
    """Japanese or Korean, where the letters leave no doubt."""
    kana, letters = len(re.findall("[ぁ-ゖァ-ヺ]", text)), len(re.findall(r"[ぁ-ゖァ-ヺ\u3400-\u9fff가-힣]", text))
    return "" if not letters else "ja" if kana > 0.2 * letters else "ko" if len(re.findall("[가-힣]", text)) > 0.5 * letters else ""


def repetition(text: str) -> float:
    """How much shorter a text can be written, which is a lot for the same words over and over. Whisper's own figure is for
    everything it wrote in half a minute, and would let good lines suffer for one bad one among them."""
    raw = text.strip().encode()
    return len(raw) / len(zlib.compress(raw)) if raw else 0.0


SIGNS = {0xFE51: "、", 0xF970: "。"}  # what Whisper now and then writes instead of a comma or a full stop


def certainty(result: list) -> float:
    """How sure Whisper is of what it wrote, where the same words over and over count for nothing."""
    parts = [(max(0.1, s.end - s.start), -3.0 if repetition(s.text) > 5 else s.avg_logprob) for s in result if s.text.strip()]
    return sum(a * b for a, b in parts) / sum(a for a, _ in parts) if parts else -9.0


def before_loop(words: list) -> list:
    """What was said before Whisper began to write the same over and over, with the first time of that."""
    m = re.search(r"(.{1,24}?)\1{4,}", "".join(w.word for w in words))
    out, n = [], 0
    for w in words if m and m.start() >= 6 else []:
        n += len(w.word)
        if n > m.end(1):
            break
        out.append(w)
    return out


def only_kana(text: str) -> bool:
    """Whether a longer Japanese text has hardly a Chinese character. Cheers and exclamations have none either, but they are short or repeat themselves."""
    kana, kanji = re.findall("[ぁ-ゖ]", text), re.findall(r"[\u3400-\u9fff]", text)
    return len(kana) >= 40 and len(set(kana)) >= 20 and len(kanji) * 25 < len(kana)


class LanguageMemory:
    """Keeps the language stable: one unsure segment should not flip the whole stream."""

    AGAIN = 8  # times that a language already known is relied on before it is looked at again
    FOOLED = 3  # times in a row that something only sounded like a language, until that is no reason any more to listen twice

    def __init__(self):
        self.counts: dict[str, float] = {}
        self.relied = 0
        self.expected = ""
        self.fooled: dict[str, int] = {}  # language -> how often in a row it was not that one after all

    def expect(self, lang: str) -> None:
        """What a programme like this one is spoken in. It counts as long as nothing else was understood."""
        if lang != self.expected:
            self.expected = lang
            if lang and not self.counts:
                self.counts[lang] = 1.7

    def rely(self) -> str:
        """What is usually spoken, unless it is time to have another look. For pieces that come every other second."""
        self.relied = (self.relied + 1) % self.AGAIN
        return self.usual if self.relied else ""

    @property
    def usual(self) -> str:
        """What nearly everything so far was spoken in, once there is enough to go by."""
        best = max(self.counts, key=self.counts.__getitem__, default="")
        return best if best and self.counts[best] >= max(1.7, 0.8 * sum(self.counts.values())) else ""

    def choose(self, lang: str, prob: float) -> str:
        """What to listen in, when a piece sounds like this language."""
        return lang if prob >= 0.75 or not self.counts else max(self.counts, key=self.counts.__getitem__)

    def heard(self, lang: str, prob: float) -> None:
        """Something was understood in this language."""
        for k in self.counts:
            self.counts[k] *= 0.9
        self.counts[lang] = self.counts.get(lang, 0) + prob
        self.fooled.pop(lang, None)

    def settle(self, lang: str, prob: float) -> str:
        """The same for an engine that says the language together with the words."""
        if prob < 0.75 and self.counts:
            return self.choose(lang, prob)
        self.heard(lang, prob)
        return lang

    def mistook(self, lang: str) -> None:
        """What was taken for this language turned out to be another."""
        if lang in self.counts:
            self.counts[lang] *= 0.25

    def fooled_by(self, lang: str) -> bool:
        """Whether speech that sounds like this language keeps turning out to be another, as with music behind the talk."""
        return self.fooled.get(lang, 0) >= self.FOOLED

    def doubt(self) -> None:
        """Nothing was understood: the next piece is looked at again instead of relying on what is known."""
        self.relied = -1


# --------------------------------------------------------------------------- local Whisper


def add_msvc_dlls(own: Path = Path(sys.prefix)) -> None:
    """Lets ONNX Runtime and CTranslate2 find Microsoft's C++ library in the environment on a computer that has it nowhere else.
    A library that is loaded already is taken by whatever asks for its name."""
    if sys.platform != "win32":
        return
    for name in ("msvcp140.dll", "msvcp140_1.dll"):
        try:
            ctypes.WinDLL(name)
        except OSError:
            if (own / name).exists():
                ctypes.WinDLL(str(own / name))


def _add_cuda_dlls() -> None:
    """Make the pip-installed cuBLAS/cuDNN visible to CTranslate2."""
    if sys.platform != "win32":
        return
    for site in map(Path, sys.path):
        for sub in ("cublas", "cudnn", "cuda_nvrtc"):
            d = site / "nvidia" / sub / "bin"
            if d.is_dir() and str(d) not in os.environ["PATH"]:
                os.add_dll_directory(str(d))
                os.environ["PATH"] = f"{d};{os.environ['PATH']}"


EFFORT = {"large-v3": 0.395, "large-v3-turbo": 0.15, "medium": 0.25, "small": 0.15}  # seconds for that piece of work on the computer
# of our tests; the last two only by the size of the model


class _Memory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


@lru_cache(1)
def _cards() -> tuple:
    """The library of the NVIDIA driver, and its cards."""
    nvml, count, cards = ctypes.CDLL("nvml.dll" if os.name == "nt" else "libnvidia-ml.so.1"), ctypes.c_uint(), []
    if nvml.nvmlInit_v2() or nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)):
        return nvml, []
    for i in range(count.value):
        card = ctypes.c_void_p()
        if not nvml.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(card)):
            cards.append(card)
    return nvml, cards


def room() -> int | None:
    """How many MB of the largest NVIDIA card are free. Takes no time, unlike nvidia-smi."""
    try:
        nvml, cards = _cards()
        found = [m for c in cards if not nvml.nvmlDeviceGetMemoryInfo(c, ctypes.byref(m := _Memory()))]
        return max(found, key=lambda m: m.total).free >> 20 if found else None
    except (OSError, AttributeError):
        return None


class LocalWhisper:
    """The shared faster-whisper model. Loading and decoding happen on one worker thread."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(1, "whisper")
        self.lock = threading.Lock()
        self.model = None
        self.key = self.timed = None  # which model is there, and which one was timed
        self.usual: dict[tuple[str, str], float] = {}  # model and text -> how well that fits noise
        self.state = "idle"  # idle | downloading | loading | ready | error
        self.detail = ""
        self.device = ""
        self.tight = False  # whether it has to do with half the space on the graphics card
        self.least: float = float("inf")  # MB that were free there at the fullest moment since the last piece
        self.progress = 0.0
        self.listeners: list = []

    def _set(self, state: str, detail: str = "", progress: float = 0.0):
        self.state, self.detail, self.progress = state, detail, progress
        for fn in list(self.listeners):
            fn()

    def status(self) -> dict:
        return {"state": self.state, "detail": self.detail, "device": self.device,
                "progress": round(self.progress, 3), "model": self.key[0] if self.key else ""}

    @staticmethod
    def repo(name: str) -> str:
        from faster_whisper.utils import _MODELS

        return _MODELS.get(name, name)

    @classmethod
    def installed(cls, name: str) -> bool:
        return Path(name).is_dir() or (MODELS_DIR / cls.repo(name).replace("/", "--") / ".complete").exists()

    def _fetch(self, name: str) -> str:
        if Path(name).is_dir():
            return name
        target = MODELS_DIR / self.repo(name).replace("/", "--")
        if (target / ".complete").exists():
            return str(target)
        repo = self.repo(name)
        if repo in WHISPER:
            return self._from_anywhere(name, repo, target)
        from huggingface_hub import HfApi, snapshot_download

        patterns = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
        self._set("downloading", f"正在下载模型 {name}")
        try:
            info = HfApi().model_info(repo, files_metadata=True)
        except Exception as e:
            raise EngineError(f"无法访问模型 {repo}：{str(e)[:160]}", True) from e
        import fnmatch

        total = sum(f.size or 0 for f in info.siblings if any(fnmatch.fnmatch(f.rfilename, p) for p in patterns)) or 1
        with growing(target, lambda size: self._set("downloading", f"正在下载模型 {name}（{size / 1e6:.0f}/{total / 1e6:.0f} MB）", min(size / total, 0.99))):
            try:
                snapshot_download(repo, local_dir=str(target), allow_patterns=patterns, revision=info.sha)
            except Exception as e:
                raise EngineError(f"模型下载失败，请检查网络后重试：{str(e)[:160]}", True) from e
        (target / ".complete").write_text(info.sha or "", "utf-8")
        return str(target)

    def _from_anywhere(self, name: str, repo: str, target: Path) -> str:
        """A model whose files are known beforehand, so that a mirror may send them."""
        revision, files = WHISPER[repo]
        total, done = sum(f[1] for f in files), 0
        for file, size, checksum in files:
            tell = lambda have, done=done: self._set("downloading", f"正在下载模型 {name}（{(done + have) / 1e6:.0f}/{total / 1e6:.0f} MB）", min((done + have) / total, 0.99))
            tell(0)
            try:
                fetch(hugging_face(repo, revision, file), target / file, size, checksum, tell)
            except ValueError as e:
                raise EngineError("模型文件校验失败，请重试", True) from e
            except OSError as e:
                raise EngineError(f"模型下载中断（支持断点续传），请检查网络后重试：{str(e)[:160]}", True) from e
            done += size
        shutil.rmtree(target / ".cache", ignore_errors=True)  # what versions before 3.9.4 left half done
        (target / ".complete").write_text(revision, "utf-8")
        return str(target)

    def _load(self, name: str, device: str):
        key = (name, device)
        if self.model is not None and self.key == key:
            return self.model
        self.model = None
        left = room()  # before anything else, since PLaMo may be loading at the same time
        if left is not None and PLAMO.coming():
            left -= SPACE
        try:
            _add_cuda_dlls()
            import ctranslate2
            from faster_whisper import WhisperModel

            path = self._fetch(name)
            self._set("loading", f"正在加载模型 {name}")
            gpu = device != "cpu" and ctranslate2.get_cuda_device_count() > 0
            if device == "cuda" and not gpu:
                raise EngineError("未检测到可用 NVIDIA 显卡，请将运行设备改为“自动”或“CPU”", True)
            model = None
            if gpu:
                # At work it takes a third more for moments. To find out in the middle of a live stream that it is too much costs a gap of 14 seconds.
                if left is not None and left < 1.35 * (Path(path) / "model.bin").stat().st_size / 2 ** 20 + SPARED:
                    log.warning("%d MB of the graphics card are left for Whisper, loading it in half the space", left)
                    self.tight = True
                able = ctranslate2.get_supported_compute_types("cuda")
                if "float16" not in able:  # cards before the RTX 20 series
                    self.tight = True
                try:
                    model = WhisperModel(path, device="cuda", compute_type="float16" if not self.tight else "int8_float16" if "int8_float16" in able else "int8_float32")
                    log.info("Whisper is on the graphics card, in %s", model.model.compute_type)
                    model.transcribe(np.zeros(RATE, np.float32), language="en")  # surfaces missing DLLs now
                    self.device = "GPU"
                except Exception as e:  # noqa: BLE001
                    if device == "cuda":
                        raise EngineError(f"GPU 初始化失败：{str(e)[:200]}", True) from e
                    log.warning("GPU unavailable, using the CPU: %s", e)
                    model = None
            if model is None:
                model = WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=max(4, (os.cpu_count() or 8) // 2))
                self.device = "CPU"
            self.model, self.key = model, key
            self._set("ready", f"{name} · {self.device}", 1.0)
            return model
        except EngineError as e:
            self.key = None
            self._set("error", str(e))
            raise
        except Exception as e:
            self.key = None
            self._set("error", f"模型加载失败：{str(e)[:200]}")
            raise EngineError(self.detail, True) from e

    async def ensure(self, name: str, device: str):
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._load, name, device)

    def _effort(self) -> float:
        """How much longer than on the computer of our tests a fixed piece of work takes: as many words out of noise as
        somebody says in some seconds, since the model may not stop earlier."""
        model, took = self.model, []
        noise = np.random.default_rng(0).normal(0, 0.05, RATE * 9).astype(np.float32)
        end = model.hf_tokenizer.token_to_id("<|endoftext|>")
        for _ in range(4):
            t = time.perf_counter()
            list(model.transcribe(noise, language="ja", beam_size=5, temperature=0.0, condition_on_previous_text=False, without_timestamps=True,
                                  max_new_tokens=40, suppress_tokens=[-1, end], no_speech_threshold=None, log_prob_threshold=None,
                                  compression_ratio_threshold=None)[0])
            took.append(time.perf_counter() - t)
            if sum(took) > 3:  # so slow that once is enough
                break
        return min(took) / EFFORT.get(self.key[0], EFFORT["large-v3"])

    async def effort(self, again: bool = False) -> float | None:
        """See `_effort`. Done once for every time that a model was loaded, unless asked for `again`."""
        if self.state != "ready" or self.timed == self.key and not again:
            return None
        self.timed = self.key
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._effort)

    def _run(self, seg: Segment, *args) -> list[Line]:
        words, lang = self._words(seg, *args)
        return to_lines(words, lang, seg)

    def watch(self) -> None:
        """Is called twice a second. The card is at its fullest in the middle of the work, when nothing can be changed."""
        if self.model is not None and self.device == "GPU" and not self.tight and (left := room()) is not None:
            self.least = min(self.least, left)

    def crowded(self) -> bool:
        """Whether other programs leave so little of the graphics card that everything takes many times as long, and nothing more can be
        saved here. A game that was started in the middle of a stream held up the subtitles for a minute and a half."""
        return self.model is not None and self.device == "GPU" and self.tight and (left := room()) is not None and left < ROOM

    def _spare(self) -> None:
        """Once the graphics card is full, a piece takes minutes instead of a second. In half the space it hears nearly as well."""
        self.watch()
        left, self.least = self.least, float("inf")
        if left < ROOM:
            log.warning("only %d MB of the graphics card are left, loading Whisper again in half the space", left)
            self.tight, self.model = True, None

    def _words(self, seg: Segment, name: str, device: str, lang: str, custom: str, memory: LanguageMemory, channel: str = "",
               names: list[str] = (), hurry: int = 0) -> tuple[list[tuple[float, float, str]], str]:
        """What is said in a segment, word by word, and in which language. `hurry`: 1 for two attempts at most, 2 for one."""
        self._spare()
        model, auto, prob, relied = self._load(name, device), lang == "auto", 0.0, False
        if auto and hurry and (usual := memory.rely()):
            lang, relied = usual, True
        elif auto:
            found, prob, _ = model.detect_language(seg.audio)
            lang = memory.choose(found, prob := prob if seg.sure else min(prob, 0.5))
            prob = prob if lang == found and (prob >= 0.75 or not memory.counts) else 0.0

        enough = min(200 if hurry else 400, 24 + 10 * len(seg.audio) // 16000)  # words for the time

        def listen(most: int | None, names: list[str] = names, once: bool = False) -> list:
            return list(model.transcribe(
                seg.audio, language=lang, initial_prompt=prompts.whisper_prompt(custom, lang, channel) or None, hotwords="、".join(names) or None, beam_size=5,
                temperature=[0.0] if hurry == 2 or once else [0.0, 0.4] if hurry else [0.0, 0.6], condition_on_previous_text=False,
                word_timestamps=True, vad_filter=False, max_new_tokens=most, no_repeat_ngram_size=STUCK if hurry else 0,
                best_of=2,  # the usual five take another gigabyte of the graphics card, which stands still for minutes once that is full
            )[0])

        so_far: dict[str, list] = {}  # language -> what was heard in it. Radio with music sounded Korean, and went through this four times

        def hear() -> list:
            if lang not in so_far:
                try:  # laughter can send it into a loop that takes seconds to end
                    so_far[lang] = listen(enough if hurry else None)
                except ValueError:  # too much together with a long prompt
                    so_far[lang] = listen(None)
            return so_far[lang]

        result, words = hear(), []
        if relied and result and max(s.avg_logprob for s in result) < -0.25:
            # Told a wrong language, which a song at the start is enough for, it translates instead of writing down what is said.
            found, sure, _ = model.detect_language(seg.audio)
            if found != lang and sure >= 0.75 and not memory.fooled_by(found):
                memory.mistook(lang)
                lang, prob = found, sure
                result = hear()
        if auto and memory.expected not in ("", lang) and lang != memory.usual:
            # Shouts and hums pass for any language, and what is said next is then translated into that. Whichever it is surer of was spoken.
            first, other, lang = result, lang, memory.expected
            result = hear()
            if certainty(result) > certainty(first):
                memory.mistook(other)
                memory.fooled[other] = memory.fooled.get(other, 0) + 1
                prob = 0.75
            else:
                result, lang = first, other
        # Music behind the talk makes Japanese sound like Korean to it, also with great certainty. It then still writes
        # Japanese, but takes a whole sentence for one word. What is written says better what is spoken.
        written = auto and written_in("".join(s.text for s in result if s.avg_logprob > (-0.6 if s.no_speech_prob < 0.6 else -0.4)))
        if written and written != lang:
            memory.mistook(lang)
            memory.fooled[lang] = memory.fooled.get(lang, 0) + 1
            lang, prob = written, 2.0
            result = hear()
        if names and not hurry and lang == "ja" and only_kana("".join(s.text for s in result)):
            result = listen(None, [])  # names in kana among the hints have made it write everything like that, which hides the meaning
        if names and reads_out("".join(s.text for s in result), names, prompts.whisper_prompt(custom, lang, channel)):
            log.info("dropped what was only read out: %r", "".join(s.text for s in result))
            result = listen(None, [])
            if reads_out("".join(s.text for s in result), names, prompts.whisper_prompt(custom, lang, channel)):
                result = []
        told = put_in(text := "".join(s.text for s in result), names, channel if channel.strip() in prompts.whisper_prompt("", lang, channel) else "")
        if told:  # what is really said is heard without being told as well, if only by its sound
            kept, names, channel = (names, channel), [x for x in names if plain(x) not in told], "" if plain(channel) in told else channel
            again = listen(enough if hurry else None, names)
            if any(heard_in(x, "".join(s.text for s in again)) for x in told):
                names, channel = kept
            else:
                log.info("nobody said what it was told: %r, but %r", text, "".join(s.text for s in again))
                result = again
        if names and not hurry and any(repetition(s.text) > 5 for s in result):
            again = listen(enough, [], True)  # with a list to look at, it gets stuck more easily
            if certainty(again) > certainty(result):
                result = again
        for s in result:
            # What the detector took for a pause may be talk drowned in noise, or an invention of the model.
            voice = seg.voiced(seg.audio_start + s.start, seg.audio_start + s.end) >= 0.4
            sure = voice and s.no_speech_prob < 0.35 and s.avg_logprob > -0.8
            length = s.words[-1].end - s.words[0].start if s.words else s.end - s.start
            if (s.no_speech_prob > 0.6 and s.avg_logprob < -0.7 or not voice and s.avg_logprob < -1
                    or too_fast(s.text, length) or is_junk(s.text, sure)
                    or repetition(s.text) > (5 if hurry else 10)  # the same words over and over; the next look may do better
                    or hurry and auto and s.avg_logprob < -0.7 and lang != memory.usual):  # sure neither of the words nor of the language: music
                log.info("dropped likely hallucination: %r (%.1f s, no speech %.2f, certainty %.2f)", s.text, length, s.no_speech_prob, s.avg_logprob)
                said = before_loop(s.words or []) if s.no_speech_prob < 0.6 and not hurry else []
                a, b = (seg.audio_start + said[0].start, seg.audio_start + said[-1].end) if said else (0.0, 0.0)
                if not said or seg.voiced(a, b) < 0.4 or is_junk(start := "".join(w.word for w in said), False) or too_fast(start, b - a):
                    continue
                log.info("but not its beginning: %r", start)
            else:
                said = s.words or []
            for w in said:
                # Whisper sometimes writes a full-width digit one where it means an exclamation mark.
                word = "！" if w.word.strip() == "１" else re.sub("(?<=[！？!?。])、", "", w.word.translate(SIGNS))  # nor a comma there, copied from the names
                words.append((seg.audio_start + float(w.start), seg.audio_start + float(w.end), word))  # not numpy's: comparing those gives no true bool
        if auto and not words:
            memory.doubt()
        elif auto and prob:
            memory.heard(lang, prob)
        return words, lang

    async def transcribe(self, *args) -> list[Line]:
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._run, *args)

    def _lay(self, sound: np.ndarray, several: list[list[str]], name: str, device: str) -> list[list[tuple[float, float] | None]]:
        """Where each line of a text begins in half a minute of sound at most, in which they are said or sung one after the other, and how
        sure that is. It also finds words that it would not have made out by itself. `several` texts are tried one by one."""
        from faster_whisper.audio import pad_or_trim

        model = self._load(name, device)
        features = model.feature_extractor(sound)
        encoded = model.encode(pad_or_trim(features, 3000))
        return [self._laid(model, encoded, min(features.shape[-1], 3000), texts) for texts in several]

    @staticmethod
    def _laid(model, encoded, frames: int, texts: list[str]) -> list[tuple[float, float] | None]:
        from faster_whisper.tokenizer import Tokenizer

        spelt = Tokenizer(model.hf_tokenizer, model.model.is_multilingual, task="transcribe", language=written_in("".join(texts)) or "en")
        lines = [[t for t in spelt.encode(x) if t < spelt.eot] for x in texts]
        while sum(map(len, lines)) > MOST_LAID:
            lines.pop()
        if not any(lines):
            return [None] * len(texts)
        found = model.model.align(encoded, spelt.sot_sequence, [[t for x in lines for t in x]], frames, median_filter_width=7)[0]
        sure = np.array(found.text_token_probs)
        first: dict[int, float] = {}  # token -> when it begins
        for token, moment in found.alignments:
            first.setdefault(token, moment / 50)
        out, at = [], 0
        for x in lines:
            times = [first[k] for k in range(at, at + len(x) + 1) if k in first]
            # The pause before a line is counted to its first sound, so that the second one tells better when it begins.
            out.append((max(times[0], times[1] - max(0.2, float(np.median(np.diff(times))))), float(sure[at:at + len(x)].mean())) if len(x) > 1 and len(times) > 2 else None)
            at += len(x)
        return out + [None] * (len(texts) - len(out))

    async def lay(self, *args) -> list[list[tuple[float, float] | None]]:
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._lay, *args)

    def _encoded(self, sound: np.ndarray, name: str, device: str) -> tuple:
        import ctranslate2
        from faster_whisper.audio import pad_or_trim

        model = self._load(name, device)
        features = model.feature_extractor(sound)
        return self.key, np.array(model.encode(pad_or_trim(features, 3000)).to_device(ctranslate2.Device.cpu)), min(features.shape[-1], 3000)

    def _fits(self, encoded: tuple, texts: list[str], lang: str) -> list[float]:
        import ctranslate2
        from faster_whisper.tokenizer import Tokenizer

        key, sound, frames = encoded
        if self.key != key or self.model is None:
            raise EngineError("another model was loaded meanwhile")
        spelt = Tokenizer(self.model.hf_tokenizer, self.model.model.is_multilingual, task="transcribe", language=lang)
        words = [[t for t in spelt.encode(x) if t < spelt.eot][:MOST_FITTED] or [220] for x in texts]
        out: list[float] = []
        for at in range(0, len(words), 4):  # no more at once, or it takes another gigabyte of the memory of the graphics card
            part = words[at:at + 4]
            many = ctranslate2.StorageView.from_array(np.ascontiguousarray(np.repeat(sound, len(part), 0)))
            out += [float(np.log(np.array(x.text_token_probs) + 1e-4).mean()) for x in self.model.model.align(many, spelt.sot_sequence, part, frames, median_filter_width=7)]
        return out

    async def fits(self, sound: np.ndarray, texts: list[str], name: str, device: str) -> list[float]:
        """How much better every text fits half a minute of sound than it fits noise. Done in small steps, between which others can be heard."""
        loop = asyncio.get_running_loop()
        order = sorted(range(len(texts)), key=lambda k: (written_in(texts[k]) or "en", len(texts[k])))

        async def each(sound: np.ndarray, which: list[int]) -> dict[int, float]:
            encoded, out = await loop.run_in_executor(self.pool, self._encoded, sound, name, device), {}
            for lang in dict.fromkeys(written_in(texts[k]) or "en" for k in which):
                mine = [k for k in which if (written_in(texts[k]) or "en") == lang]
                for at in range(0, len(mine), 24):
                    part = mine[at:at + 24]
                    out |= dict(zip(part, await loop.run_in_executor(self.pool, self._fits, encoded, [texts[k] for k in part], lang)))
            return out

        if new := [k for k in order if (name, texts[k]) not in self.usual]:
            noise = np.random.default_rng(0).normal(0, 0.05, RATE * 27).astype(np.float32)
            self.usual |= {(name, texts[k]): v for k, v in (await each(noise, new)).items()}
        found = await each(sound, order)
        return [found[k] - self.usual[name, texts[k]] for k in range(len(texts))]

    async def words(self, *args) -> tuple[list[tuple[float, float, str]], str]:
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._words, *args)


LOCAL = LocalWhisper()
SPARE = LocalWhisper()  # for another model beside it, when both listen to a recording


# --------------------------------------------------------------------------- engine front


class Instead:
    """The settings with another engine for recognition."""

    def __init__(self, cfg: Config, **instead: str):
        self.cfg, self.instead = cfg, {"careful": "off", "second": "off"} | instead

    def __getitem__(self, key):
        return self.cfg[key] | self.instead if key == "asr" else self.cfg[key]

    def key(self, provider: str) -> str:
        return self.cfg.key(provider)


class Recognizer:
    """Picks the configured engine for every segment, so setting changes apply mid-stream."""

    def __init__(self, cfg: Config | Instead, http: aiohttp.ClientSession, usage: Usage, terms: Terms | None = None, whisper: LocalWhisper | None = None):
        self.cfg, self.http, self.usage = cfg, http, usage
        self.whisper = whisper or LOCAL
        self.terms = terms or Terms(cfg, http, usage)
        self.memory = LanguageMemory()
        self.listener = Listener(cfg, http, usage, self.terms)
        self.gone = False  # this account cannot use the model that listens to recordings
        self._other: Recognizer | None = None
        self._which: tuple[str, str, str] | None = None
        self.tried = self.rough = 0.0  # seconds of this recording that were heard once, and how many of them were hard to make out

    @property
    def provider(self) -> str:
        return self.cfg["asr"]["provider"]

    @property
    def model(self) -> str:
        return self.cfg["asr"]["models"].get(self.provider, "").strip()

    @property
    def concurrency(self) -> int:
        return {"local": 1, "agy": 3, "codex": 2}.get(self.provider, 4)

    @property
    def named(self) -> bool:
        """Whether the engine can be told which names to expect."""
        return self.provider in ("elevenlabs", "gemini") or self._modern(self.model) or listens(self.provider, self.model)

    def _modern(self, model: str) -> bool:
        """OpenAI's present model, which takes words to listen for and several languages."""
        return self.provider == "openai" and model.startswith("gpt-transcribe")

    @property
    def careful(self) -> str:
        """Which part of a recording a better model listens to: "all", what was "hard" to make out, or nothing."""
        return self.cfg["asr"]["careful"] if self.provider == "openai" and not self.gone and not listens("openai", self.model) else "off"

    @property
    def thorough(self) -> bool:
        """Whether the better model hears all of this recording: because it is to, or because so much was hard to make out
        that the rest has mistakes as well, which nobody notices."""
        return self.careful == "all" or self.careful == "hard" and self.rough > max(ROUGH, MUCH * self.tried)

    @property
    def leaves(self) -> float:
        """Seconds of talk without a line after which it is worth hearing them once more by themselves, 0 for never. The model that
        translates as well sometimes passes over what many say at once. The local one only does so after it got caught in the
        same word over and over; in shorter gaps it had good reasons, and asked again it invents something."""
        return 8.0 if self.provider == "local" else 5.0 if self.cfg.along() else 0.0

    @property
    def longest(self) -> int:
        """How many seconds a piece may last where there is time. Cut less often, fewer sentences are torn apart. Without
        times for the words, though, nobody would know when each of the many lines is due."""
        if listens(self.provider, self.model) and not ENDLESS.search(self.model) or self.thorough:
            return 45
        return 30 if listens(self.provider, self.model) or self.provider in ("elevenlabs", "local") else 0

    @property
    def absent(self) -> bool:
        """Whether it is a local model that is still to be fetched, see switching.py. Until then nothing is heard."""
        return self.provider == "local" and not LocalWhisper.installed(self.cfg["asr"]["local_model"])

    @property
    def other(self) -> Recognizer | None:
        """A second engine that hears recordings as well, if the viewer wants one. Each catches words that the other misses.
        Beside the local Whisper it may be a Whisper of another size, if there is a graphics card to run both."""
        name, size, device = (self.cfg["asr"][k] for k in ("second", "local_model", "device"))
        both = name == self.provider == "local"
        if name == self.provider and not both or name not in ("local", *CLIS, *self.cfg["providers"]) or both and self.whisper.device == "CPU":
            return None
        if both:
            size, device = "large-v3-turbo" if size != "large-v3-turbo" else "large-v3", "cuda"  # if they do not both fit, it does without
        if self._other is None or self._which != (name, size, device):
            self._which = name, size, device
            self._other = Recognizer(Instead(self.cfg, provider=name, local_model=size, device=device), self.http, self.usage, self.terms, SPARE if both else LOCAL)
        return self._other

    @property
    def follows(self) -> bool:
        """Whether it can hear the same seconds several times: it says when each word was spoken, costs nothing and is quick enough."""
        return self.provider == "local" and self.whisper.device != "CPU"

    async def follow(self, seg: Segment, once: str = "") -> tuple[list[tuple[float, float, str]], str]:
        """The words of the newest seconds of a stream, in a hurry. `once`: in this language, without another attempt when they
        make no sense, and without the names, which music brings it to read out."""
        asr = self.cfg["asr"]
        self.memory.expect(self.terms.language)
        self.usage.audio_seconds += seg.end - seg.start
        hints = ("", self.memory, "", [], 2) if once else (self.cfg["prompts"]["asr"], self.memory, self.terms.channel, self.terms.calls(), 1)
        return await self.whisper.words(seg, asr["local_model"], asr["device"], once or asr["language"], *hints)

    async def lay(self, sound: np.ndarray, several: list[list[str]]) -> list[list[tuple[float, float] | None]]:
        """Where the lines of texts that may be in the sound begin, and how sure that is."""
        asr = self.cfg["asr"]
        return await self.whisper.lay(sound, several, asr["local_model"], asr["device"])

    async def fits(self, sound: np.ndarray, texts: list[str]) -> list[float]:
        """How well each of many texts fits the sound, 0 being as well as noise."""
        asr = self.cfg["asr"]
        return await self.whisper.fits(sound, texts, asr["local_model"], asr["device"])

    async def prepare(self) -> None:
        asr = self.cfg["asr"]
        if self.absent:
            return
        if self.provider == "local":
            await self.whisper.ensure(asr["local_model"], asr["device"])
        elif self.provider in CLIS:
            await cli.warm(self.provider, self.model, ears=True)
        else:
            need_key(self.provider, self.cfg.key(self.provider))

    async def transcribe(self, seg: Segment, leisure: bool = False, said: list[tuple[str, str]] = (), again: bool = False) -> list[Line]:
        """`leisure`: nobody waits for this yet, so it may take longer and be done better. `said`: the lines before, with their
        translation, for a model that translates as well. `again`: nothing was made out here, and hints would only be read out."""
        asr, p = self.cfg["asr"], self.cfg["prompts"]
        lang = asr["language"]
        if self.provider == "local":
            self.memory.expect(self.terms.language)
            self.usage.audio_seconds += len(seg.audio) / RATE
            return await self.whisper.transcribe(seg, asr["local_model"], asr["device"], lang, p["asr"], self.memory, self.terms.channel, [] if again else self.terms.calls())

        model = self.model
        audio = np.pad(seg.audio, (0, max(0, RATE // 2 - len(seg.audio))))
        seconds = len(seg.audio) / RATE
        if self.provider in CLIS:
            self.usage.audio_seconds += seconds
            if self.cfg.along():
                return await self._along(model, to_wav(audio), seg, said)
            return await self._listen(self.provider, model, to_wav(audio), seg, leisure)
        key = self.cfg.key(self.provider)
        need_key(self.provider, key)
        base = self.cfg["providers"][self.provider]["base_url"].rstrip("/")

        if self.provider == "elevenlabs":
            lines = await self._elevenlabs(seg, base, key, model, to_pcm(audio), lang)
            self.usage.add(audio=seconds)
            return lines
        wav = to_wav(audio)
        self.usage.audio_seconds += seconds

        if listens(self.provider, model):
            return await self._listen(self.provider, model, wav, seg, leisure)
        if self.provider == "gemini":
            words = await self.listener.words(model, wav, seconds, lang if lang != "auto" else self.memory.usual)
            spoken = self._spoken("".join(w for _, _, w in words))
            return to_lines([(seg.audio_start + a, seg.audio_start + b, w) for a, b, w in words], spoken, seg)
        thorough = leisure and self.thorough
        if thorough and (lines := await self._again(wav, seg)) is not None:
            return lines
        if self.provider == "deepseek":
            text, found, hard = await self._deepseek(base, key, wav), "", False
        else:
            text, found, hard = await self._openai(base, key, model, audio, lang, p["asr"], seg.sure)
        self.usage.add()
        if leisure and not thorough and self.careful == "hard":
            self.tried += seconds
            if hard:
                self.rough += seconds
                if (lines := await self._again(wav, seg)) is not None:
                    return lines
        # Without timestamps a short sentence joined to the next would stay up through the pause between them.
        merge = 0.0 if longest_pause(seg) >= 0.7 else 5.0
        lines = time_lines(split_text(squash_repeats(text), merge=merge), seg, found or ("" if lang == "auto" else lang))
        return [x for x in lines if not is_junk(x.text, seg.sure, seg.sure)]

    async def _listen(self, provider: str, model: str, wav: bytes, seg: Segment, think: bool = False) -> list[Line]:
        lang = self.cfg["asr"]["language"]
        rows = await self.listener.hear(provider, model, wav, len(seg.audio) / RATE, lang if lang != "auto" else self.memory.usual, think)
        spoken = self._spoken("".join(text for _, text in rows))
        lines = place(rows, seg, spoken)
        for line in lines:
            if (own := tongue(line.text)) in ("ja", "ko"):  # several may be spoken in one piece
                line.lang = own
        return drop_loops([x for x in lines if not is_junk(x.text, seg.sure, seg.sure)])

    async def _along(self, model: str, wav: bytes, seg: Segment, said: list[tuple[str, str]]) -> list[Line]:
        """The lines together with their translation. The model divides them itself, so that both parts of a line belong together."""
        lang = self.cfg["asr"]["language"]
        rows = await self.listener.along(self.provider, model, wav, len(seg.audio) / RATE, lang if lang != "auto" else self.memory.usual, said)
        spoken = self._spoken("".join(text for _, text, _ in rows))
        lines, last = [], len(seg.audio) / RATE
        for i, (at, text, zh) in enumerate(rows):
            start = min(max(at, lines[-1].end - seg.audio_start if lines else 0.0), last - 0.3)
            end = min([last, start + max(1.0, SLOW * weight(text)), *(max(b, start + 0.3) for b, *_ in rows[i + 1:i + 2])])
            own = tongue(text)
            lines.append(Line(seg.audio_start + start, seg.audio_start + max(end, start + 0.3), text, own if own in ("ja", "ko") else spoken, zh))
        return drop_loops([x for x in lines if not is_junk(x.text, seg.sure, seg.sure)])

    async def _again(self, wav: bytes, seg: Segment) -> list[Line] | None:
        """What a better model hears in a piece of a recording, or None if it is of no use."""
        try:
            return await self._listen("openai", CAREFUL, wav, seg) or (None if seg.sure else [])
        except EngineError as e:
            self.gone = self.gone or e.status in (401, 403, 404)
            log.warning("no careful listening: %s", e)
            return None

    def _spoken(self, text: str) -> str:
        """The language of what was heard, for models that do not say it."""
        if (chosen := self.cfg["asr"]["language"]) != "auto":
            return chosen
        found = tongue(text)
        return self.memory.settle(found, 0.9 if len(text) > 12 else 0.5) if found else self.memory.usual

    async def _openai(self, base, key, model, audio, lang, prompt, sure) -> tuple[str, str, bool]:
        """What was said, in which language, and whether it was hard to make out."""
        modern = self._modern(model)
        fields: dict = {"model": model, "response_format": "json"} | ({"include[]": ["logprobs"]} if modern else {})
        if prompt.strip():
            fields["prompt"] = prompt.strip() if modern else prompts.whisper_prompt(prompt)
        # Told what is being spoken, the model gives up less often in noise. It still writes down what is said in another language.
        if hint := lang if lang != "auto" else self.memory.usual if modern else "":
            fields["languages[]" if modern else "language"] = [hint] if modern else hint
        known = self.terms.calls() if modern else []
        if known:
            fields["keywords[]"] = known

        async def ask(f, wav):
            async def send(f):
                try:
                    return await request(self.http, self.provider, "POST", f"{base}/audio/transcriptions",
                                         headers=auth(self.provider, key), make_data=upload(f, wav), timeout=40)
                except EngineError as e:
                    # The API names array fields without the brackets the form encoding needs.
                    if e.param and f"{e.param}[]" in f:
                        e.param += "[]"
                    raise

            data = await Tolerant.call((base, model), f, ("include[]", "keywords[]", "languages[]", "prompt", "language", "response_format"), send)
            return data, str(data.get("text") or "").strip()

        data, text = await ask(fields, to_wav(audio))
        if modern and (recites(text, known) or not text and sure):
            # Where voices are hard to make out it answers with nothing, or with the words it was given. Louder and without them it finds some.
            data, text = await ask({k: v for k, v in fields.items() if k != "keywords[]"}, to_wav(audio * min(8.0, 0.9 / max(1e-4, float(np.abs(audio).max())))))
        langs = data.get("languages") or []
        found = langs[0].get("code", "") if langs and isinstance(langs[0], dict) else str(data.get("language") or "")
        if modern and found and lang == "auto":
            self.memory.settle(found, 0.9 if len(audio) > 3 * RATE else 0.5)
        return text, found, modern and doubtful(data, len(audio) / RATE)

    async def _elevenlabs(self, seg, base, key, model, pcm, lang) -> list[Line]:
        fields: dict = {"model_id": model, "file_format": "pcm_s16le_16", "timestamps_granularity": "word", "tag_audio_events": "false"}
        if lang != "auto":
            fields["language_code"] = lang
        # It takes no prompt, only words to listen for. More than a hundred would cost extra.
        known = dict.fromkeys((*self.terms.hints(), *self.terms.many()))
        if known := [x for x in known if len(x) <= 40 and len(x.split()) <= 5 and not re.search(r"[<>{}\[\]\\]", x)][:100]:
            fields["keyterms"] = known

        async def send(f):
            return await request(self.http, "elevenlabs", "POST", f"{base}/speech-to-text", headers=auth("elevenlabs", key),
                                 make_data=upload(f, pcm, "speech.pcm", "application/octet-stream"), timeout=40)

        data = await Tolerant.call((base, model), fields, ("keyterms", "tag_audio_events", "language_code"), send)
        words, gap = [], ""
        for w in data.get("words") or []:
            if w.get("type") == "spacing":
                gap = " "
            elif w.get("type", "word") == "word" and w.get("start") is not None:
                words.append((seg.audio_start + w["start"], seg.audio_start + (w.get("end") or w["start"]), gap + str(w.get("text") or "")))
                gap = ""
        found = str(data.get("language_code") or "")
        found = SHORT_CODES.get(found, found)
        if words and lang == "auto":  # one or two words are often put down to another language, however sure it is
            prob = float(data.get("language_probability") or 0)
            found = self.memory.settle(found, prob if len(seg.audio) > 3 * RATE else min(prob, 0.5))
        return to_lines(words, found, seg)

    async def _deepseek(self, base, key, wav) -> str:
        data = await request(self.http, "deepseek", "POST", f"{base.removesuffix('/v1')}/v1/tools/asr",
                             headers=auth("deepseek", key), make_data=upload({}, wav), timeout=40)
        return re.sub(r"<\|\w+\|>", "", str(data.get("text") or "")).strip()  # now and then a mark of the model's own slips out
