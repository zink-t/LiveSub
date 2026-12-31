"""Settings storage. API keys are encrypted with Windows DPAPI before they reach disk."""
from __future__ import annotations

import base64
import copy
import ctypes
import json
import logging
import os
import re
import sys
import threading
from pathlib import Path

BESIDE = Path(__file__).resolve().parent.parent / "data"  # made by setup.ps1; versions before 3.1 kept everything in the user's folder
RUNTIME = Path(os.environ.get("LIVESUB_HOME") or (BESIDE if BESIDE.is_dir() else Path.home() / ".livesub"))
CONFIG_FILE = RUNTIME / "config.json"
CACHE_DIR = RUNTIME / "cache"
MODELS_DIR = RUNTIME / "models"
STATE_FILE = RUNTIME / "server.json"  # where the running server listens
LOCK_FILE = RUNTIME / "server.lock"
LOG_FILE = RUNTIME / "server.log"


def move_old(old: Path, new: Path) -> None:
    """Until version 3.9.5 two folders had Chinese names. What is in the new one already stays."""
    if not old.is_dir():
        return
    try:
        new.mkdir(parents=True, exist_ok=True)
        for file in old.iterdir():
            if not (new / file.name).exists():
                file.rename(new / file.name)
        if not any(old.iterdir()):
            old.rmdir()
    except OSError as e:
        logging.getLogger(__name__).warning("%s cannot be moved: %s", old, e)

PROVIDERS = ("openai", "elevenlabs", "deepseek", "gemini", "custom")
CLIS = ("codex", "agy")  # command lines that are used with a subscription instead of a key
HEARS_ONLY = ("local", "elevenlabs")  # engines that recognise speech but cannot translate
ENV_KEYS = {
    "openai": ("OPENAI_API_KEY", "OPENAI_KEY"),
    "elevenlabs": ("ELEVENLABS_API_KEY", "ELEVEN_API_KEY", "XI_API_KEY", "ELEVENLABS_KEY"),
    "deepseek": ("DEEPSEEK_API_KEY", "DEEPSEEK_KEY"),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_KEY"),
    "custom": (),
}
MISSPELT = {"elevenlabs": re.compile(r"elev\w{0,3}labs\w*key", re.I)}  # a name that is easy to get wrong

TOTAL = (10, 30)  # seconds that "calm" live streams can be behind

DEFAULTS: dict = {
    "version": 8,  # of these defaults
    "asr": {
        "provider": "local",
        "language": "auto",
        "local_model": "large-v3-turbo",  # large-v3 where the graphics card has plenty of room, see server.py
        "device": "auto",
        # OpenAI, recordings: which part a better model listens to, "hard" for what was hard to make out, "all" or "off"
        "careful": "hard",
        # recordings: another engine that hears them as well. The translator is given what both understood. "off" or its name
        "second": "off",
        "models": {
            "openai": "gpt-transcribe",
            "elevenlabs": "scribe_v3",
            "gemini": "gemini-4-carbon",
            "deepseek": "tools/asr",
            "custom": "whisper-1",
            "codex": "gpt-6.3-astra",
            "agy": "gemini-helium",
        },
    },
    "translate": {
        # "same" = use the recognition provider for translation as well. "plamo" = PLaMo on this computer.
        # "along" = the command line that hears translates in the same breath.
        # "codex" and "agy" = the command lines of Codex and Antigravity
        "provider": "none",
        "models": {
            "openai": "gpt-6.1-terra",
            "deepseek": "deepseek-flash",
            "gemini": "gemini-helium",
            "custom": "",
            "codex": "gpt-6.1-terra",
            "agy": "gemini-helium",
        },
    },
    "providers": {
        "openai": {"key": "", "base_url": "https://api.openai.com/v1"},
        "elevenlabs": {"key": "", "base_url": "https://api.elevenlabs.io/v1"},
        "deepseek": {"key": "", "base_url": "https://api.deepseek.com"},
        "gemini": {"key": "", "base_url": "https://generativelanguage.googleapis.com/v1beta"},
        "custom": {"key": "", "base_url": "http://127.0.0.1:11434/v1"},
    },
    "prompts": {"asr": "", "instructions": ""},
    # which file of the folder 知识库 to use: "ask" lets the viewer choose for every new channel, see choice.py, "auto" is the one that
    # fits the page, "off" none, and anything else the name of a topic
    "knowledge": "ask",
    "knowledge_since": 0.0,  # when that was set. What was said about a channel later than that counts for the channel
    "make_knowledge": False,  # whether a subscription writes a file about the topic of a page that has none, see making.py
    "make_model": "",  # which model does it, as "codex/gpt-…" or "agy/gemini-…". Without that it is the dearest one, see thinker.py
    "make_effort": "medium",  # how much thought goes into it, in the words of the maker of the model
    "find_model": "",  # the same for finding the video of a page, see finding.py
    "find_effort": "medium",
    # what becomes of songs: "heard" writes down what is understood, "quiet" leaves them without subtitles,
    # "lyrics" shows the lyrics from the net with their times and translation as soon as a song is recognised
    "songs": "lyrics",
    "presets": [],
    # for live streams, see pace.py: "near" is as close to the live moment as the engines allow, "calm" stays `total` seconds behind
    "sync": {"mode": "calm", "total": 15},
    # noisy: also recognise what is as loud as talk although the detector notices no voice in it
    "segment": {"threshold": 0.5, "noisy": True},
    "stream": {"quality": "best"},
    "ui": {},
    "configured": False,
}

# Defaults up to a version that others do much better than. They were saved along with everything else, so they are no choice.
REPLACED = ((1, "asr", "gemini", "gemini-3.5-flash-lite"), (1, "translate", "openai", "gpt-6-luna"), (4, "translate", "gemini", "gemini-3.5-flash-lite"))


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    buf = ctypes.create_string_buffer(data, len(data))
    src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    dst = _Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst)):
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(dst.pbData, ctypes.c_void_p))


def seal(text: str) -> str:
    if not text:
        return ""
    if sys.platform != "win32":
        return "plain:" + text
    return "dpapi:" + base64.b64encode(_dpapi(text.encode(), True)).decode()


def unseal(text: str) -> str:
    if text.startswith("dpapi:"):
        try:
            return _dpapi(base64.b64decode(text[6:]), False).decode()
        except (OSError, ValueError):
            return ""  # written by another Windows account: treat as "no key"
    return text[6:] if text.startswith("plain:") else text


def _registry() -> list[dict[str, str]]:
    """The environment variables as Windows would give them to a new program: those of the computer, and those of the user."""
    out: list[dict[str, str]] = []
    if sys.platform == "win32":
        import winreg

        for root, path in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"), (winreg.HKEY_CURRENT_USER, "Environment")):
            try:
                with winreg.OpenKey(root, path) as key:
                    rows = [winreg.EnumValue(key, i) for i in range(winreg.QueryInfoKey(key)[1])]
            except OSError:
                continue
            out.append({name.upper(): value for name, value, _ in rows if isinstance(value, str)})
    return out


def environment() -> dict[str, str]:
    """The environment variables of this program, and those set since Chrome, which started it, was started."""
    return {k: v for part in (*_registry(), {k.upper(): v for k, v in os.environ.items()}) for k, v in part.items()}


def folders_on_path() -> list[str]:
    """Where programs are looked for, with the folders that were added since this program was started."""
    parts = [os.environ.get("PATH", ""), *(os.path.expandvars(x.get("PATH", "")) for x in _registry())]
    return list(dict.fromkeys(x for part in parts for x in part.split(os.pathsep) if x))


def merge(base: dict, patch: dict) -> dict:
    """Recursively merge `patch` into `base`, in place. Keys unknown to `base` are ignored."""
    for k, v in patch.items():
        if k not in base:
            continue
        cur = base[k]
        if isinstance(cur, dict) and k != "ui":
            if isinstance(v, dict):
                merge(cur, v)
        elif isinstance(cur, bool):
            base[k] = bool(v)
        elif isinstance(cur, (int, float)):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                base[k] = v
        elif isinstance(v, type(cur)):
            base[k] = copy.deepcopy(v)
    return base


class Config:
    def __init__(self, path: Path = CONFIG_FILE):
        self.path = path
        self._lock = threading.Lock()
        self.data = copy.deepcopy(DEFAULTS)
        self.fresh = False  # whether these are all defaults, and no model was chosen
        try:
            saved = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            saved, self.fresh = {}, True
        except (OSError, ValueError):
            # Keep the unreadable file for inspection instead of silently overwriting it.
            try:
                path.replace(path.with_suffix(".broken.json"))
            except OSError:
                pass
            saved = {}
        merge(self.data, saved)
        since = self.data["version"] if not saved or "version" in saved else 1
        for last, job, provider, old in REPLACED:
            if since <= last and self.data[job]["models"][provider] == old:
                self.data[job]["models"][provider] = DEFAULTS[job]["models"][provider]
        if since < 3 and self.data["ui"].get("mode") == "zh":  # the default until 3.1.1: translation only
            self.data["ui"]["mode"] = "both"
        if since < 6:
            if self.data["songs"] == "heard":  # the default until 3.5.0
                self.data["songs"] = "lyrics"
            if self.data["configured"]:  # who has been through the guide without this in it is not to find their quota used
                self.data["make_knowledge"] = bool(saved.get("make_knowledge"))
        if since < 8:
            if not self.data["configured"]:  # it was on until 3.8.0, without anybody having asked for it
                self.data["make_knowledge"] = False
            if self.data["knowledge"] == "auto":  # the default until then
                self.data["knowledge"] = "ask"
        if since < 7 and self.data["make_effort"] == "high":  # the default until 3.6.1, which takes long and much of a quota
            self.data["make_effort"] = "medium"
        if (old := saved.get("sync")) and self.data["sync"]["mode"] not in ("near", "calm"):
            # Until 3.1.4 there were an automatic delay of about 25 s, a fixed one, and one of 2 to 7 s.
            self.data["sync"]["mode"] = "near" if old["mode"] == "fast" else "calm"
            if old.get("mode") == "manual" and isinstance(old.get("delay"), (int, float)):
                self.data["sync"]["total"] = min(TOTAL[1], max(TOTAL[0], round(old["delay"])))
        self.data["version"] = DEFAULTS["version"]
        for p in self.data["providers"].values():
            p["key"] = unseal(p["key"])

    def __getitem__(self, key):
        return self.data[key]

    def update(self, patch: dict) -> None:
        with self._lock:
            self.fresh = False
            merge(self.data, patch)
            self._save()

    def _save(self) -> None:
        out = copy.deepcopy(self.data)
        for p in out["providers"].values():
            p["key"] = seal(p["key"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(self.path)

    def key(self, provider: str) -> str:
        if provider in CLIS:
            return ""
        saved = self.data["providers"][provider]["key"]
        if saved:
            return saved
        found = environment()
        names = [*ENV_KEYS[provider], *(n for n in found if provider in MISSPELT and MISSPELT[provider].search(n))]
        return next((found[n].strip() for n in names if found.get(n, "").strip()), "")

    def translate_provider(self) -> str:
        p = self.data["translate"]["provider"]
        if p == "along" and self.along():
            return self.data["asr"]["provider"]  # for what is to be translated once more
        if p in ("same", "along"):
            p = self.data["asr"]["provider"]
            return "none" if p in HEARS_ONLY else p
        return p

    def one_step(self) -> None:
        """A subscription that hears translates as well, in one step. Doing that in two takes more of the quota and is no better."""
        if self.data["asr"]["provider"] in CLIS and self.data["translate"]["provider"] in ("same", *CLIS):
            self.data["translate"]["provider"] = "along"

    def along(self) -> bool:
        """Whether one model hears and translates in a single step."""
        return self.data["translate"]["provider"] == "along" and self.data["asr"]["provider"] in CLIS

    def public(self) -> dict:
        """The settings as the page may see them: keys are replaced by a hint."""
        out = copy.deepcopy(self.data)
        for name, p in out["providers"].items():
            saved = p.pop("key")
            key = self.key(name)
            p["key_source"] = "saved" if saved else ("env" if key else "none")
            p["key_hint"] = ("…" + key[-4:]) if len(key) > 12 else ("已填写" if key else "")
        return out
