"""No network, real installations or personal data."""
import asyncio
import hashlib
import io
import json
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from livesub import server, updates
from livesub.config import Config

VERSION = "4.0.0"


def metadata():
    return {"tag_name": "v4.0.0", "draft": False, "prerelease": False, "assets": [{
        "name": "LiveSub-4.0.0.zip", "state": "uploaded", "size": 1000, "digest": "sha256:" + "a" * 64,
        "browser_download_url": "https://github.com/zink-t/LiveSub/releases/download/v4.0.0/LiveSub-4.0.0.zip"}]}


def test_stable_numeric_versions():
    assert updates.numbers("3.10.0") > updates.numbers("3.9.99")
    assert updates.release(metadata(), "3.99.9").version == VERSION
    assert updates.release(metadata(), VERSION) is None
    assert updates.release(metadata(), "5.0.0") is None


@pytest.mark.parametrize("change", [{"tag_name": "v4.0.0-rc1"}, {"prerelease": True}, {"draft": True}, {"assets": []}])
def test_invalid_release(change):
    with pytest.raises(updates.UpdateError):
        updates.release(metadata() | change, "3.9.11")


@pytest.mark.parametrize("change", [{"digest": None}, {"size": updates.MAX_ZIP + 1},
                                    {"browser_download_url": "https://example.org/LiveSub-4.0.0.zip"}])
def test_untrusted_asset(change):
    info = metadata()
    info["assets"][0].update(change)
    with pytest.raises(updates.UpdateError):
        updates.release(info, "3.9.11")


def package(extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in updates.REQUIRED:
            data = (updates.ROOT / name).read_bytes()
            if name in ("extension/manifest.json", "extension/backend.js", "livesub/__init__.py"):
                data = data.replace(updates.__version__.encode(), VERSION.encode())
            z.writestr(name, data)
        for name, value in (extra or {}).items():
            z.writestr(name, value)
    data = buf.getvalue()
    return data, updates.Release(VERSION, "", len(data), hashlib.sha256(data).hexdigest())


@pytest.mark.parametrize("path", ["../escape", "livesub/../escape", "livesub\\..\\escape", "C:/evil", "extension/file:ads",
                                  "extension/NUL.txt", "extension/App.js", "installer/.. /bad"])
def test_zip_paths(tmp_path, path):
    with pytest.raises(updates.UpdateError):
        updates.unpack(*package({path: "no"}), tmp_path)


def test_untouched_data_and_corrupt_package(tmp_path, monkeypatch):
    root = tmp_path / "LiveSub"
    for name in updates.REQUIRED:
        (root / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copy2(updates.ROOT / name, root / name)
    private = ["data/config.json", "data/models/saved", "knowledge/topic.json", "lyrics/song.json"]
    for name in private:
        (root / name).parent.mkdir(exist_ok=True, parents=True)
        (root / name).write_text("keep")
    data, asset = package(dict.fromkeys(private, "bad"))
    with pytest.raises(updates.UpdateError, match="SHA-256"):
        updates.install(data[:-1], asset, root)
    assert not list(root.glob(".livesub-*"))
    requirements = root / "requirements.txt"
    original = requirements.read_bytes()
    requirements.write_text("other")
    with pytest.raises(updates.UpdateError, match="运行环境"):
        updates.install(data, asset, root)
    requirements.write_bytes(original)
    monkeypatch.setattr(updates.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    with pytest.raises(updates.UpdateError, match="启动前"):
        updates.install(data, asset, root)
    manifest = root / "extension/manifest.json"
    assert json.loads(manifest.read_text("utf-8"))["version"] == updates.__version__
    monkeypatch.setattr(updates.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    updates.install(data, asset, root)
    assert json.loads(manifest.read_text("utf-8"))["version"] == VERSION
    assert all((root / n).read_text() == "keep" for n in private)
    with pytest.raises(updates.UpdateError, match="版本已变化"):
        updates.install(data, asset, root)


def test_rollback_after_partial_write(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    (tmp_path / "a").write_text("original")
    for n in "abc":
        (stage / n).write_text("new")
    real = Path.replace

    def deny(self, dest):
        if self.name == "c":
            raise PermissionError
        return real(self, dest)

    monkeypatch.setattr(Path, "replace", deny)
    with pytest.raises(PermissionError):
        updates.replace_files(tmp_path, stage, set("abc"))
    assert (tmp_path / "a").read_text() == "original"
    assert not (tmp_path / "b").exists()
    assert not list(tmp_path.glob(".livesub-*"))


def test_startup_and_install(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "Config", lambda: Config(tmp_path / "config.json"))
    monkeypatch.setattr(server, "clean_cache", lambda: None)
    # Model singletons outlive a test server, including simulated downloads in other suites.
    for model in (server.LOCAL, server.SPARE, server.PLAMO):
        monkeypatch.setattr(model, "state", "idle")
    seen = []
    asset = updates.release(metadata(), "3.9.11")

    async def main():
        wait = asyncio.Event()

        async def check():
            await wait.wait()
            return asset

        async def download(url, size, timeout):
            assert url == asset.url
            return b"package"

        monkeypatch.setattr(updates, "latest", check)
        monkeypatch.setattr(updates, "fetch", download)
        monkeypatch.setattr(updates, "install", lambda data, release: seen.append((data, release)))
        app = server.App()
        async with TestClient(TestServer(app.build())) as client:
            async def post(body, headers=None):
                return await client.post("/api/update", json=body, headers=headers)

            assert (await client.get("/api/ping")).status == 200
            assert app.updates.state == "checking"
            wait.set()
            await app.checking
            assert app.updates.state == "available"
            body = {"action": "install", "version": VERSION}
            origin = {"Origin": server.EXTENSION_ORIGIN}
            assert (await post(body)).status == 403
            assert (await post(body | {"url": "https://example.com/"}, origin)).status == 409
            assert (await post(body | {"version": "4.1.0"}, origin)).status == 409
            server.LOCAL.state = "downloading"
            assert (await post(body, origin)).status == 409
            server.LOCAL.state = "idle"
            app.parsers.busy = True
            assert (await post(body, origin)).status == 409
            app.parsers.busy = False
            app.session = SimpleNamespace(state="running", export=False)
            assert (await post(body, origin)).status == 409
            app.session = None
            assert not seen
            result = await post(body, origin)
            assert result.status == 200, await result.text()
            assert (await result.json())["state"] == "ready"
            assert (await post(body, origin)).status == 409
            await asyncio.wait_for(app.leaving.wait(), 3)
            assert seen == [(b"package", asset)]

    asyncio.run(main())


def test_offline_is_recoverable(monkeypatch):
    async def offline():
        raise TimeoutError()

    monkeypatch.setattr(updates, "latest", offline)
    checker = updates.Updates(lambda m: None)
    asyncio.run(checker.check())
    assert checker.state == "error" and not checker.installing and checker.asset is None
