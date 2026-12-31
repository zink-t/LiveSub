"""Anonymous GitHub release checks and in-place updates for the unpacked Windows app."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

import aiohttp

from . import __version__

ROOT = Path(__file__).resolve().parents[1]
REPO = "zink-t/LiveSub"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
MAX_ZIP = 32 << 20
REQUIREMENTS = {"requirements.txt", "requirements-gpu.txt", "requirements-kana.txt", "requirements-msvc.txt"}
FILES = REQUIREMENTS | {"README.md", "技术文档.md", "LICENSE", "install.bat", "setup.ps1"}
REQUIRED = REQUIREMENTS | {"livesub/__init__.py", "livesub/__main__.py", "livesub/server.py", "livesub/host.py",
                           "livesub/host.bat", "livesub/extension_id.txt", "livesub/updates.py", "extension/manifest.json",
                           "extension/backend.js", "extension/app.js", "extension/software.js", "extension/panel.js", "extension/player.html", "extension/background.js"}
log = logging.getLogger(__name__)


class UpdateError(Exception):
    """A message safe to show in the player."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    digest: str


def numbers(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", version):
        raise UpdateError("无法识别 GitHub 发布的版本号。")
    return tuple(map(int, version.split(".")))


def release(info: dict, current: str) -> Release | None:
    tag = info["tag_name"]
    if info["draft"] or info["prerelease"] or not tag.startswith("v"):
        raise UpdateError("未找到有效的正式版本。")
    version = tag[1:]
    if numbers(version) <= numbers(current):
        return None
    name = f"LiveSub-{version}.zip"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    for a in info["assets"]:
        if a["name"] != name or a["state"] != "uploaded" or a["browser_download_url"] != url:
            continue
        digest = a.get("digest") or ""
        if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) and 0 < a["size"] <= MAX_ZIP:
            return Release(version, url, a["size"], digest[7:])
    raise UpdateError(f"v{version} 的安装包或 SHA-256 暂不可用，请稍后重试。")


async def fetch(url: str, limit: int, timeout: int) -> bytes:
    # No player cookies, account credentials, mirrors or user-supplied URLs.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout),
                                     headers={"User-Agent": f"LiveSub/{__version__}"}) as client:
        for _ in range(3):
            async with client.get(url, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308) and url != LATEST:
                    url = r.headers.get("Location", "")
                    if url.startswith(("https://release-assets.githubusercontent.com/", "https://objects.githubusercontent.com/")):
                        continue
                    raise UpdateError("安装包下载地址异常，已停止更新。")
                if r.status in (403, 429):
                    raise UpdateError("GitHub 暂时限制了请求，请稍后再检查。")
                if r.status != 200:
                    raise UpdateError(f"GitHub 请求失败（HTTP {r.status}），请稍后重试。")
                data = bytearray()
                async for block in r.content.iter_chunked(65536):
                    if len(data) + len(block) > limit:
                        raise UpdateError("下载内容超出预期大小。")
                    data.extend(block)
                return bytes(data)
    raise UpdateError("安装包下载重定向过多。")


async def latest(current: str = __version__) -> Release | None:
    return release(json.loads(await fetch(LATEST, 1 << 20, 12)), current)


def unpack(data: bytes, asset: Release, stage: Path) -> set[str]:
    if len(data) != asset.size or hashlib.sha256(data).hexdigest() != asset.digest:
        raise UpdateError("安装包 SHA-256 校验失败，未改动程序。")
    invalid = UpdateError("安装包结构异常，已停止更新。")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 2000 or sum(i.file_size for i in entries) > 96 << 20:
            raise invalid
        roots = [i.filename[:-len("extension/manifest.json")] for i in entries
                 if i.filename.endswith("extension/manifest.json")]
        if len(roots) != 1 or roots[0] not in ("", f"LiveSub-{asset.version}/", f"LiveSub-{asset.version}/" * 2):
            raise invalid
        prefix = roots[0]
        files, seen = set(), set()
        for entry in entries:
            if entry.is_dir():
                continue
            if (not entry.filename.startswith(prefix) or stat.S_ISLNK(entry.external_attr >> 16)
                    or entry.orig_filename != entry.filename):
                raise invalid
            name = entry.filename[len(prefix):]
            parts = name.split("/")
            if (name.casefold() in seen or "\\" in name or any(
                    not p or p.startswith(".") or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
                    or re.search(r'[<>:"|?*\x00-\x1f]', p) for p in parts)):
                raise invalid
            seen.add(name.casefold())
            # User topics, lyrics, models, environments and settings are never replaced.
            if name not in FILES and parts[0] not in ("livesub", "extension", "installer"):
                continue
            if "__pycache__" in parts or name.endswith((".pyc", ".pyo")):
                raise invalid
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, target.open("xb") as out:
                shutil.copyfileobj(source, out)
            files.add(name)
        if not REQUIRED <= files:
            raise invalid
        return files


def validate(stage: Path, root: Path, version: str) -> None:
    def read(folder, name):
        return (folder / name).read_text("utf-8-sig")

    manifest = json.loads(read(stage, "extension/manifest.json"))
    if (manifest["version"] != version or manifest["key"] != json.loads(read(root, "extension/manifest.json"))["key"]
            or read(stage, "livesub/extension_id.txt").strip() != read(root, "livesub/extension_id.txt").strip()
            or f"const VERSION = '{version}';" not in read(stage, "extension/backend.js")):
        raise UpdateError("安装包版本或扩展标识不一致。")
    if any(read(stage, name) != read(root, name) for name in REQUIREMENTS):
        raise UpdateError("新版本需要更换运行环境，请从发布页下载并运行 install.bat 更新。")
    # Test imports with the installed interpreter and a clean home before replacing any files.
    probe = ("import sys; sys.path.insert(0, sys.argv[1]); from livesub import server, host, __version__; "
             "sys.exit(0 if __version__ == sys.argv[2] else 1)")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(stage), version],
                            cwd=stage, env=os.environ | {"LIVESUB_HOME": str(stage / "probe")},
                            capture_output=True, timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise UpdateError("新版本后台未通过启动前检查，已保留当前版本。")


def replace_files(root: Path, stage: Path, files: set[str]) -> None:
    # Keep backups on the same volume. Replace the manifest last, after the new modules are present.
    backup = Path(tempfile.mkdtemp(prefix=".livesub-backup-", dir=root))
    changed = []
    try:
        for name in sorted(files, key=lambda n: (n == "extension/manifest.json", n)):
            dest, src, old = root / name, stage / name, backup / name
            if dest.resolve() != dest:
                raise UpdateError("程序目录包含链接，未能安全更新。")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                if src.read_bytes() == dest.read_bytes():
                    continue
                old.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, old)
                # Timestamp-based Python caches also compare size, often unchanged for a version bump.
                if name.endswith(".py") and int(dest.stat().st_mtime) == int(src.stat().st_mtime):
                    stamp = int(src.stat().st_mtime) + 1
                    os.utime(src, (stamp, stamp))
            src.replace(dest)
            changed.append((dest, old))
    except Exception:
        failed = False
        for dest, old in reversed(changed):
            try:
                if old.exists():
                    old.replace(dest)
                else:
                    dest.unlink(missing_ok=True)
            except OSError:
                failed = True
        if failed:
            raise UpdateError(f"部分文件未能恢复，请保留 {backup.name} 并运行安装程序修复。")
        shutil.rmtree(backup, ignore_errors=True)
        raise
    shutil.rmtree(backup, ignore_errors=True)


def install(data: bytes, asset: Release, root: Path = ROOT) -> None:
    root = root.resolve()
    if (root / ".git").exists():
        raise UpdateError("当前为源码仓库，请在安装目录使用一键更新。")
    current = json.loads((root / "extension/manifest.json").read_text("utf-8"))["version"]
    if numbers(asset.version) <= numbers(current):
        raise UpdateError("本地版本已变化，请重启 LiveSub 后重试。")
    with tempfile.TemporaryDirectory(prefix=".livesub-stage-", dir=root, ignore_cleanup_errors=True) as temp:
        stage = Path(temp)
        files = unpack(data, asset, stage)
        validate(stage, root, asset.version)
        replace_files(root, stage, files)


class Updates:
    def __init__(self, broadcast):
        self.broadcast = broadcast
        self.asset: Release | None = None
        self.state = "idle"
        self.message = ""

    @property
    def installing(self):
        return self.state in ("downloading", "installing", "ready")

    def view(self):
        return {"current": __version__, "latest": self.asset.version if self.asset else "",
                "state": self.state, "message": self.message}

    def report(self, state, message=""):
        self.state, self.message = state, message
        self.broadcast({"type": "update", "update": self.view()})

    async def check(self):
        if self.state == "checking" or self.installing:
            return
        self.asset = None
        self.report("checking")
        try:
            self.asset = await latest()
            self.report("available" if self.asset else "current")
        except Exception as exc:
            self.failed(exc)

    def failed(self, exc):
        log.warning("LiveSub update: %s", type(exc).__name__)
        if isinstance(exc, UpdateError):
            message = str(exc)
        elif self.state == "installing":
            message = "无法安装更新，请检查目录写入权限、文件占用和安装包。"
        else:
            message = "无法连接 GitHub 或读取发布信息，请稍后重试。"
        self.report("error", message)

    async def apply(self):
        asset = self.asset
        if not asset or self.installing:
            return
        self.report("downloading")
        try:
            data = await fetch(asset.url, asset.size, 90)
            self.report("installing")
            await asyncio.to_thread(install, data, asset)
            self.report("ready")
        except Exception as exc:
            self.failed(exc)
