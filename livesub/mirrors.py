"""Fetches models and programs from whichever site answers. Hugging Face cannot be reached from mainland China, and GitHub often not, so
that mirrors stand in for them. What a file has to be is known beforehand by its checksum, so it does not matter who sends it."""
from __future__ import annotations

import errno
import hashlib
import logging
import subprocess
import sys
import threading
import time
import urllib.request
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, urlsplit

log = logging.getLogger("livesub.mirrors")
HEADERS = {"User-Agent": "Mozilla/5.0"}
ANSWER = 6.0  # seconds that a site has to answer, before those that did are preferred
STILL = 20  # seconds without any data until another site is tried
SLOW, LOOK = 200_000, 20.0  # bytes a second below which another site is tried once, and the seconds over which that is measured
TRIES = 6  # times in a row that nothing comes from anywhere
GAIN = 1_000_000  # bytes after which a try was not in vain
FRESH = 900  # seconds that it is remembered which sites answer
GITHUB = ("", "https://gh-proxy.com/", "https://ghproxy.net/")  # put in front of the address

PYPI = "https://pypi.org/simple", "https://files.pythonhosted.org"  # where packages of Python are listed, and where they lie
CHINA = tuple((f"{at}/simple", at) for at in ("https://pypi.tuna.tsinghua.edu.cn", "https://mirrors.aliyun.com/pypi", "https://mirrors.ustc.edu.cn/pypi",
                                              "https://mirrors.cloud.tencent.com/pypi", "https://repo.huaweicloud.com/repository/pypi"))
# What is fetched a part of to see how fast they are: a package of 550 MB that is needed for graphics cards.
SAMPLE = "/packages/20/e2/fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl"
PART, LOOKED = 3_000_000, 5.0  # bytes of it, and the seconds that this may take
ENOUGH, BETTER = 1_000_000, 1.5  # bytes a second with which nobody looks further, and how much faster a mirror has to be

_answers: dict[str, tuple[float, bool]] = {}  # site -> when it was asked, and whether it answered


def hugging_face(repo: str, revision: str, name: str) -> list[str]:
    """Where a file of a model is. ModelScope has the same models under the same names, but only their newest state."""
    name = quote(name)
    return [f"https://huggingface.co/{repo}/resolve/{revision}/{name}", f"https://modelscope.cn/models/{repo}/resolve/master/{name}",
            f"https://hf-mirror.com/{repo}/resolve/{revision}/{name}"]


def github(url: str) -> list[str]:
    return [front + url for front in GITHUB]


def _site(url: str) -> str:
    return urlsplit(url).netloc


def _open(url: str, have: int, until: int | None = None):
    ask = {"Range": f"bytes={have}-{'' if until is None else until}"} if have or until is not None else {}
    return urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS | ask), timeout=STILL)


def _sorted(urls: list[str]) -> list[str]:
    """Those first that answer. All are asked at once: a blocked site may take minutes to fail."""
    def ask(url: str) -> None:
        try:
            with _open(url, 0, 0) as r:
                r.read(1)
            _answers[_site(url)] = time.time(), True
        except (OSError, ValueError, HTTPException) as e:
            log.info("%s does not answer: %s", _site(url), e)
            _answers[_site(url)] = time.time(), False

    late = time.time() - FRESH
    if len(urls) > 1 and any(_answers.get(_site(u), (0, False))[0] < late for u in urls):
        for u in urls:
            _answers.pop(_site(u), None)
            threading.Thread(target=ask, args=(u,), daemon=True).start()
        end = time.monotonic() + ANSWER
        while time.monotonic() < end and not _answers.get(_site(urls[0]), (0, False))[1] and not all(_site(u) in _answers for u in urls):
            time.sleep(0.05)
        for u in urls:  # what did not answer in time counts as asked, too
            _answers.setdefault(_site(u), (time.time(), False))
    return sorted(urls, key=lambda u: not _answers.get(_site(u), (0, False))[1])


def _right(path: Path, size: int, checksum: str) -> bool:
    if path.stat().st_size != size:
        return False
    known = hashlib.sha256()
    with open(path, "rb") as f:
        while data := f.read(1 << 20):
            known.update(data)
    return known.hexdigest() == checksum


def fetch(urls: list[str], path: Path, size: int, checksum: str, tell=lambda have: None, go_on=lambda: None) -> None:
    """Downloads a file to `path`, and carries on with what is there of it, also with another site. `tell` is given the bytes so far,
    and `go_on` may raise something to stop. Raises an OSError if no site has it, and a ValueError if what they have is something else."""
    part = path.with_name(path.name + ".part")
    if path.exists():
        if _right(path, size, checksum):
            return
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    sites, slow, failed, wrong = _sorted(urls), set(), 0, 0
    log.info("%s comes from %s", path.name, _site(sites[0]))
    while True:
        go_on()
        have = part.stat().st_size if part.exists() else 0
        if have >= size:
            if _right(part, size, checksum):
                part.replace(path)
                return
            part.unlink()
            log.warning("%s from %s is not what it should be", path.name, _site(sites[0]))
            wrong += 1
            if wrong > len(sites):
                raise ValueError(path.name)
            sites.append(sites.pop(0))
            continue
        begun = have
        try:
            with _open(sites[0], have) as r, open(part, "ab" if r.status == 206 else "wb") as f:
                have = begun = f.tell()
                told, seen, before = 0.0, time.monotonic(), have
                while have < size and (data := r.read1(1 << 18)):
                    go_on()
                    f.write(data)
                    have += len(data)
                    now = time.monotonic()
                    if now - told > 0.7:
                        told = now
                        tell(have)
                    if now - seen > LOOK:
                        if have - before < SLOW * (now - seen) and len(slow) < len(sites) - 1:
                            slow.add(sites[0])
                            raise OSError(f"only {(have - before) / (now - seen) / 1000:.0f} KB/s")
                        seen, before = now, have
            if have < size:
                raise OSError("ended early")
        except (OSError, HTTPException) as e:
            if getattr(e, "errno", 0) == errno.ENOSPC:
                raise
            failed = 0 if have - begun > GAIN else failed + 1
            log.warning("%s from %s: %s", path.name, _site(sites[0]), e)
            if failed >= TRIES:
                raise e if isinstance(e, OSError) else OSError(str(e)) from e
            _answers[_site(sites[0])] = time.time(), False  # so that the next file is asked for elsewhere
            sites.append(sites.pop(0))
            if failed >= len(sites):
                time.sleep(2 ** (failed - len(sites)))


def _speed(site: tuple[str, str]) -> float:
    """Bytes a second, or 0 if it does not answer."""
    index, files = site
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{index}/budoux/", headers=HEADERS), timeout=LOOKED) as r:
            r.read()
        begun, have = time.monotonic(), 0
        with urllib.request.urlopen(urllib.request.Request(files + SAMPLE, headers=HEADERS | {"Range": f"bytes=0-{PART - 1}"}), timeout=LOOKED) as r:
            while have < PART and time.monotonic() - begun < LOOKED and (data := r.read1(1 << 16)):
                have += len(data)
        return have / max(0.001, time.monotonic() - begun)
    except (OSError, ValueError, HTTPException):
        return 0.0


def _speeds(sites) -> dict[str, float]:
    """All at once. Whoever has not come to an end by then counts as not answering."""
    found = {}
    threads = [threading.Thread(target=lambda s=s: found.__setitem__(s[0], _speed(s)), daemon=True) for s in sites]
    for t in threads:
        t.start()
    end = time.monotonic() + LOOKED + 3
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    return {s[0]: found.get(s[0], 0.0) for s in sites}


def _chosen_by_user() -> bool:
    """Whether pip was told where to look, or not to."""
    try:
        said = subprocess.run([sys.executable, "-m", "pip", "--disable-pip-version-check", "config", "list"], capture_output=True, text=True, errors="replace",
                              timeout=30, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "index" in said


def package_sites() -> list[str]:
    """Where pip should look, the best first. Empty if that is settled already."""
    if _chosen_by_user():
        return []
    speeds = _speeds([PYPI])
    if speeds[PYPI[0]] < ENOUGH:
        speeds |= _speeds(CHINA)
    log.info("sites for packages, KB/s: %s", {_site(k): round(v / 1000) for k, v in speeds.items()})
    order = sorted((k for k, v in speeds.items() if v), key=lambda k: -speeds[k] * (BETTER if k == PYPI[0] else 1))
    return order[:3] or [PYPI[0], CHINA[0][0], CHINA[1][0]]  # nothing could be measured, which need not mean that nothing works


# The Whisper models that can be chosen: state of the repository, and name, size and checksum of its files.
WHISPER = {
    "Systran/faster-whisper-tiny": ("d90ca5fe260221311c53c58e660288d3deb8d356", (
        ("config.json", 2249, "a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8"),
        ("model.bin", 75538270, "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1"),
        ("tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
        ("vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    )),
    "Systran/faster-whisper-base": ("ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66", (
        ("config.json", 2309, "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a"),
        ("model.bin", 145217532, "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"),
        ("tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
        ("vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    )),
    "Systran/faster-whisper-small": ("536b0662742c02347bc0e980a01041f333bce120", (
        ("config.json", 2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
        ("model.bin", 483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
        ("tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
        ("vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    )),
    "Systran/faster-whisper-medium": ("08e178d48790749d25932bbc082711ddcfdfbc4f", (
        ("config.json", 2257, "3622a2ddc41ec0e0fd4e68c13c6830f03b90c38d89aaad184de02c8c642cf807"),
        ("model.bin", 1527906378, "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae"),
        ("tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
        ("vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    )),
    "mobiuslabsgmbh/faster-whisper-large-v3-turbo": ("0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf", (
        ("config.json", 2263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
        ("model.bin", 1617884929, "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
        ("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
        ("tokenizer.json", 2710337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
        ("vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
    )),
    "Systran/faster-whisper-large-v3": ("edaa852ec7e145841d8ffdb056a99866b5f0a478", (
        ("config.json", 2394, "a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9"),
        ("model.bin", 3087284237, "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1"),
        ("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
        ("tokenizer.json", 2480617, "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca"),
        ("vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
    )),
    "distil-whisper/distil-large-v3.5-ct2": ("9793ccc07920e0f830e1dba0343efcdf0ef8c903", (
        ("config.json", 2690, "90c55f775cc4e0bb17293d0bf12f96557a486f20dea886fabd8e6075a3588b21"),
        ("model.bin", 1512927867, "c58b88b8585ffcd2135fddaaf421ce72cb223b32edea70d156aed1dea319a119"),
        ("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
        ("tokenizer.json", 2480645, "b3c8202bbf06d8ee4232c5984baa563784ac4737e2e7fdc42fa180200d3cfcdb"),
        ("vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
    )),
}


if __name__ == "__main__":  # for setup.ps1, which has nothing but Python at that time
    print("\n".join(package_sites()))
