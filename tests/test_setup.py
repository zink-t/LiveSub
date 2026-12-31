"""setup.ps1 on made-up computers. Nothing is downloaded: pip gets no index, or a folder of empty packages. Chrome's part of the registry is not touched."""
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path

import pytest

from livesub import kana

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the installer is for Windows")
SETUP = Path(__file__).parent.parent / "setup.ps1"
SYSTEM = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
LIST = "@echo Python not found!\n@echo  -3.8-64\n@echo  -3.13-64\n"


@pytest.fixture
def tmp_path():
    """A shorter path than pytest's own: the installer refuses long ones."""
    folder = Path(tempfile.mkdtemp(prefix="ls"))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


def run(home: Path, target: Path | str, *folders: Path, args: tuple = (), hosts: str = "HKCU:\\Software\\LiveSubTest\\none", setup: Path = SETUP, **more: str) -> tuple[int, str]:
    """Runs the installer for a user whose folder is `home`, on a computer with only these folders on the path."""
    home.mkdir(parents=True, exist_ok=True)
    path = ";".join(map(str, (*folders, SYSTEM, SYSTEM / "WindowsPowerShell" / "v1.0")))
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "PIP_", "PATH"))} | {
        "PATH": path, "PATHEXT": ".COM;.EXE;.BAT;.CMD", "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "ProgramFiles": str(home / "none"), "PIP_NO_INDEX": "1", "PIP_CONFIG_FILE": "nul"} | more
    done = subprocess.run([str(SYSTEM / "WindowsPowerShell" / "v1.0" / "powershell.exe"), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(setup),
                           "-Target", str(target), "-Hosts", hosts, *(() if "-From" in args else ("-From", "http://127.0.0.1:9/none")), *args], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
    return done.returncode, done.stdout.decode("utf-8", "replace")


def install(home: Path, *folders: Path, args: tuple = (), **more: str) -> str:
    """An installation that ends at pip at the latest."""
    code, text = run(home, home / "LiveSub", *folders, args=args, **more)
    assert code == 1 and not list(home.rglob("host.json")), text
    return text


def program(folder: Path, name: str, body: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{name}.cmd"
    file.write_text("@echo off\n" + body, "mbcs")
    return file


def launcher(folder: Path, version: str, python: Path, missing: str) -> None:
    """A `py` that has one version, and does `missing` when asked for another."""
    program(folder, "py", f'if "%1"=="-{version}" (echo {python}& exit /b 0)\n{missing}')


@pytest.mark.parametrize("missing", [LIST + "@echo not installed 1>&2\n@exit /b 103\n", LIST + "@exit /b 103\n", LIST + "@exit /b 0\n"], ids=["both", "stdout", "no error"])
def test_the_launcher_has_another_version(tmp_path, missing):
    python = program(tmp_path / "Python313", "python", "exit /b 0\n")
    launcher(tmp_path / "bin", "3.13", python, missing)
    assert f"使用 {python} 创建" in install(tmp_path / "home", tmp_path / "bin")


@pytest.fixture(scope="module")
def chinese(tmp_path_factory):
    """A real Python in a folder with a Chinese name."""
    folder = tmp_path_factory.mktemp("computer") / "张三" / "Python"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(folder)], check=True)
    return folder / "Scripts"


def test_a_python_that_warns(tmp_path):
    python = program(tmp_path / "bin", "python", "echo Error processing line 1 of some.pth 1>&2\necho %~f0\nexit /b 0\n")
    assert f"使用 {python} 创建" in install(tmp_path / "home", tmp_path / "bin")


def test_a_chinese_user_name(tmp_path, chinese):
    text = install(tmp_path / "李四", chinese)
    assert f"使用 {chinese / 'python.exe'} 创建" in text
    assert (tmp_path / "李四" / "LiveSub" / "data" / "venv" / "Scripts" / "python.exe").exists(), text
    assert "组件下载失败" in text  # got as far as pip, which has no index here


@pytest.mark.parametrize("body", [None, "echo.\nexit /b 0\n", "echo Python was not found; run without arguments to install from the Microsoft Store 1>&2\nexit /b 9009\n"],
                         ids=["nothing", "too old", "only the Store's stand-in"])
def test_no_usable_python(tmp_path, body):
    folders = [program(tmp_path / "bin", "python", body).parent] if body else []
    text = install(tmp_path / "home", *folders)
    assert "未检测到 Python，正在下载" in text and "Python 下载失败" in text


@pytest.mark.parametrize("body, card", [("echo NVIDIA One\necho NVIDIA Two\nping -n 2 127.0.0.1 >nul\nexit /b 0\n", "NVIDIA One"),
                                        ("echo NVIDIA-SMI has failed because it could not talk to the driver\nexit /b 9\n", "")], ids=["slow to end", "no driver"])
def test_the_graphics_card(tmp_path, body, card):
    program(tmp_path / "bin", "nvidia-smi", body)
    code, text = run(tmp_path / "home", "", tmp_path / "bin", args=("-Check", "-Report"))
    assert code == 0 and json.loads(text[text.index("::check ") + 8:])["gpu"] == card, text


# ---------------------------------------------------------------- a whole installation


@pytest.fixture(scope="module")
def packages(tmp_path_factory):
    """An empty package for everything LiveSub needs."""
    folder = tmp_path_factory.mktemp("packages")
    for line in ("".join(f.read_text("utf-8") for f in SETUP.parent.glob("requirements*.txt"))).splitlines():
        found = re.match(r"([\w-]+)(?:>=([\d.]+))?", line)
        if found:
            name, version = found[1].replace("-", "_"), found[2] or "1.0"
            with zipfile.ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as z:
                info = f"{name}-{version}.dist-info/"
                z.writestr(info + "METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
                z.writestr(info + "WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
                z.writestr(info + "RECORD", "")
    return folder


@pytest.fixture(scope="module")
def computer(tmp_path_factory, chinese, packages):
    """A computer on which LiveSub was installed in a folder of the viewer's choice."""
    import winreg

    home, key = tmp_path_factory.mktemp("whole") / "王五", f"Software\\LiveSubTest{uuid.uuid4().hex[:8]}"

    def again(target: Path, *args: str):
        code, text = run(home, target, chinese, args=("-Report", *args), hosts=f"HKCU:\\{key}", PIP_FIND_LINKS=str(packages))
        return code, text

    code, text = again(home / "我的 软件" / "LiveSub")
    yield home, home / "我的 软件" / "LiveSub", key, code, text, again
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key + "\\com.livesub.host")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except OSError:
        pass


def registered(key: str) -> dict:
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key + "\\com.livesub.host") as k:
        return json.loads(Path(winreg.QueryValueEx(k, "")[0]).read_text("utf-8"))


def test_everything_goes_into_the_chosen_folder(computer):
    home, target, key, code, text, _ = computer
    assert code == 0 and f"::done {target}|{target / 'data'}" in text, text
    assert registered(key)["path"] == str(target / "livesub" / "host.bat")
    for f in ("extension/manifest.json", "livesub/host.bat", "installer/window.ps1", "knowledge/虹咲.json", "install.bat", "data/venv/Scripts/python.exe"):
        assert (target / f).exists(), f
    assert not (home / ".livesub").exists() and not (target / "tests").exists() and not (target / "data" / "tmp").exists()
    assert [k for k in re.findall(r"^::(\w+)", text, re.M) if k != "log"][:3] == ["step", "python", "step"] and "::unpack" in text and "::register" in text
    # The program finds its data there, from the environment that was made for it.
    out = subprocess.run([str(target / "data" / "venv" / "Scripts" / "python.exe"), "-X", "utf8", "-c", "from livesub import config; print(config.RUNTIME)"],
                         cwd=target, env={k: v for k, v in os.environ.items() if k != "LIVESUB_HOME"}, capture_output=True, timeout=30)
    assert out.stdout.decode("utf-8").strip() == str(target / "data"), out.stderr


def test_an_update_keeps_what_is_the_viewers(computer):
    _, target, key, _, _, again = computer
    topic, model = target / "knowledge" / "虹咲.json", target / "data" / "models" / "m.bin"
    shipped = topic.read_bytes()
    model.parent.mkdir()
    model.write_text("model")
    (target / "livesub" / "host.py").write_text("old")
    code, text = again(target)
    assert code == 0 and "下载" not in text, text  # nothing new is needed
    assert (target / "livesub" / "host.py").read_text("utf-8") != "old" and model.exists() and not list(topic.parent.glob("*.new"))
    topic.write_text('{"name": "mine", "entries": []}', "utf-8")
    code, text = again(target)
    assert code == 0 and "mine" in topic.read_text("utf-8"), text
    listed = target / "data" / "shipped.json"  # as if the topic that came with the version before had been another one
    listed.write_text(json.dumps({"knowledge\\虹咲.json": "0"}), "utf-8")
    assert again(target)[0] == 0 and "mine" in topic.read_text("utf-8")
    assert topic.with_name("虹咲.json.new").read_bytes() == shipped


def test_new_needs_are_met_and_the_running_program_is_stopped(computer):
    _, target, _, _, _, again = computer
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "-m", "livesub"])
    try:
        (target / "data" / "server.json").write_text(json.dumps({"port": 1, "pid": running.pid}))
        (target / "data" / "ready").write_text("what an older version needed")
        code, text = again(target)
        assert code == 0 and "正在安装核心依赖" in text and running.wait(5) != 0, text
        assert "older" not in (target / "data" / "ready").read_text()
    finally:
        running.kill()
        (target / "data" / "server.json").unlink()


def test_a_dictionary_for_a_windows_without_japanese(computer):
    _, target, _, _, _, again = computer
    janome = lambda: list((target / "data" / "venv" / "Lib" / "site-packages").glob("janome-*"))
    reader = kana._Reader()
    assert json.loads(re.search(r"^::check (.*)$", again(target, "-Check")[1], re.M)[1])["japanese"] == bool(reader("日") and reader.windows)
    assert bool(janome()) != reader.windows  # the installer and the program agree on what this Windows knows
    code, text = again(target, "-Japanese", "Windows.Globalization.Nothing")
    assert code == 0 and "正在安装核心依赖" in text and janome(), text
    code, text = again(target, "-Japanese", "Windows.Globalization.Nothing")
    assert code == 0 and "正在安装核心依赖" not in text, text


def test_moving_takes_the_viewers_topics_along(computer):
    home, target, key, _, _, again = computer
    (target / "knowledge" / "自己的.json").write_text("{}", "utf-8")
    (target / "knowledge" / "虹咲.json").write_text('{"name": "mine", "entries": []}', "utf-8")
    new = home / "另一处"
    code, text = again(new)
    assert code == 0 and registered(key)["path"] == str(new / "livesub" / "host.bat"), text
    assert (new / "knowledge" / "自己的.json").exists() and "mine" in (new / "knowledge" / "虹咲.json").read_text("utf-8")


def test_folders_with_their_names_of_before(computer):
    home, target, key, _, _, again = computer
    old, new, words = target / "知识库", target / "knowledge", target / "data" / "lyrics"
    shutil.rmtree(target / "data" / "歌词", ignore_errors=True)
    shutil.rmtree(words, ignore_errors=True)
    (new / "虹咲.json.new").unlink(missing_ok=True)
    new.rename(old)
    (old / "虹咲.json").write_text("an older one", "utf-8")
    (old / "自己的.json").write_text("{}", "utf-8")
    (target / "data" / "shipped.json").write_text(json.dumps({"知识库\\虹咲.json": hashlib.sha256(b"an older one").hexdigest().upper()}), "utf-8")
    (target / "data" / "歌词").mkdir()
    (target / "data" / "歌词" / "虹咲.json").write_text("mine", "utf-8")
    code, text = again(target)
    assert code == 0 and not old.exists() and not (target / "data" / "歌词").exists(), text
    assert "an older" not in (new / "虹咲.json").read_text("utf-8") and (new / "自己的.json").exists() and not (new / "虹咲.json.new").exists()
    assert (words / "虹咲.json").read_text("utf-8") == "mine"
    new.rename(old)  # an installation of before, and the new version goes somewhere else
    (old / "虹咲.json").write_text('{"name": "mine", "entries": []}', "utf-8")
    other = home / "第三处"
    code, text = again(other)
    assert code == 0 and "mine" in (other / "knowledge" / "虹咲.json").read_text("utf-8") and (other / "knowledge" / "自己的.json").exists(), text
    assert old.exists()
    old.rename(new)
    assert again(target)[0] == 0


def test_the_python_it_was_made_with_is_gone(computer):
    _, target, _, _, _, again = computer
    cfg = target / "data" / "venv" / "pyvenv.cfg"
    cfg.write_text(re.sub(r"(?m)^(home|executable|base-.*?) = .*$", r"\1 = C:\\gone\\python.exe", cfg.read_text("utf-8")), "utf-8")
    code, text = again(target)
    assert code == 0 and "创建虚拟环境" in text and "gone" not in cfg.read_text("utf-8"), text


def test_data_of_an_earlier_version_stays_where_it_is(tmp_path):
    home = tmp_path / "home"
    (home / ".livesub" / "models").mkdir(parents=True)
    code, text = run(home, tmp_path / "LiveSub", args=("-Check", "-Report"))
    found = json.loads(re.search(r"^::check (.*)$", text, re.M)[1])
    assert code == 0 and found["data"] == str(home / ".livesub") and not found["python"] and not found["before"]
    install(home)
    assert not (home / "LiveSub" / "data").exists()


@pytest.mark.parametrize("target, why", [("D:\\", "请选择"), ("LiveSub", "请选择"), ("\\\\server\\share\\LiveSub", "请选择"), ("C:\\100%", "%"), ("C:\\" + "x" * 99, "过长"),
                                         (str(SYSTEM / "LiveSub"), "系统目录"), (str(Path(__file__).parent), "目标目录非空")])
def test_places_that_do_not_work(tmp_path, target, why):
    code, text = run(tmp_path, target, args=("-Report",))
    assert code == 1 and why in re.search(r"^::error (.*)$", text, re.M)[1], text


@pytest.fixture
def shelf():
    """A web server with these files. Counts what it is asked for."""
    files, asked = {}, []

    class Shelf(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            body = files.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Shelf)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield files, asked, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def package(python: Path) -> tuple[bytes, str]:
    """A small Python, packed like the real one, and its sum."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.write(python / "python.exe", "tools/python.exe")
        z.write(python.parent / "pyvenv.cfg", "tools/pyvenv.cfg")
        z.writestr("tools/Lib/some/deep/file.py", os.urandom(300_000))
        z.writestr("python.nuspec", "not a part of it")
    return out.getvalue(), hashlib.sha512(out.getvalue()).hexdigest().upper()


@pytest.mark.parametrize("report", [("-Report",), ()], ids=["window", "console"])
def test_python_is_fetched_if_there_is_none(tmp_path, chinese, shelf, report):
    files, asked, at = shelf
    files["/good"], good = package(chinese)
    files["/other"] = files["/good"][:-1000]  # as if the connection broke off, or it was another file
    home, own = tmp_path / "home", tmp_path / "home" / "LiveSub" / "data" / "python"
    args = ("-From", f"{at}/missing {at}/other {at}/good {at}/never", "-Sum", good, *report)
    text = install(home, args=args)
    assert asked == ["/missing", "/other", "/good"] and f"使用 {own / 'python.exe'} 创建" in text, text
    assert "组件下载失败" in text  # got as far as pip, which has no index here
    assert sorted(f.relative_to(own).as_posix() for f in own.rglob("*") if f.is_file()) == ["Lib/some/deep/file.py", "python.exe", "pyvenv.cfg"]
    assert str(own) in (own.parent / "venv" / "pyvenv.cfg").read_text("utf-8") and not (own.parent / "tmp" / "python.zip").exists()
    assert not report or ("::file Python" in text and re.search(rf"^::bytes \d+ {len(files['/good'])}\b", text, re.M)), text
    # What is there is not fetched again, unless it is damaged.
    shutil.rmtree(own.parent / "venv")
    assert "创建虚拟环境" in install(home, args=args) and len(asked) == 3
    shutil.rmtree(own.parent / "venv")
    (own / "python.exe").write_bytes(b"")
    assert "创建虚拟环境" in install(home, args=args) and len(asked) == 6


def test_python_cannot_be_fetched(tmp_path, shelf):
    files, asked, at = shelf
    files["/other"] = b"<html>please sign in to this network</html>"
    text = install(tmp_path / "home", args=("-From", f"http://127.0.0.1:9/none {at}/other", "-Report"))
    assert "::error Python 下载失败，请检查网络后重试。 / 下载文件校验失败。" in text and asked == ["/other"], text
    assert not (tmp_path / "home" / "LiveSub" / "data" / "python").exists()


def test_a_fetched_python_that_does_not_run(tmp_path, chinese, shelf):
    files, _, at = shelf
    with zipfile.ZipFile(buffer := io.BytesIO(), "w") as z:
        z.writestr("tools/python.exe", "not for this computer")
    files["/x"] = buffer.getvalue()
    text = install(tmp_path / "home", args=("-From", f"{at}/x", "-Sum", hashlib.sha512(files["/x"]).hexdigest(), "-Report"))
    assert "::error Python 无法运行" in text, text


def test_the_real_address_of_python():
    text = SETUP.read_text("utf-8-sig")
    places, total = re.search(r"\$From = '([^']+)'", text)[1].split(" "), re.search(r"\$Sum = '([^']+)'", text)[1]
    assert len(places) == 3 and all(p.startswith("https://") and p.endswith("/python/3.12.10/python.3.12.10.nupkg") for p in places) and re.fullmatch("[0-9A-F]{128}", total)


def test_an_update_finds_the_python_it_brought_along(tmp_path, chinese, shelf, packages):
    files, asked, at = shelf
    files["/good"], good = package(chinese)
    key, target = f"Software\\LiveSubTest{uuid.uuid4().hex[:8]}", tmp_path / "LiveSub"
    try:
        # On a computer without Microsoft's C++ library, too.
        setup = copied(tmp_path / "new", lambda s: s.replace("System32\\msvcp140_1.dll", "System32\\is_not_there.dll"))
        code, text = run(tmp_path / "home", target, args=("-From", f"{at}/good", "-Sum", good, "-Report"), hosts=f"HKCU:\\{key}", setup=setup, PIP_FIND_LINKS=str(packages))
        assert code == 0 and "msvc-runtime" in text.replace("_", "-") and registered(key), text
        code, text = run(tmp_path / "home", target, args=("-Check", "-Report"), hosts=f"HKCU:\\{key}")
        found = json.loads(re.search(r"^::check (.*)$", text, re.M)[1])
        assert found["python"] == str(target / "data" / "python" / "python.exe") and found["version"] and found["own"], text
        code, text = run(tmp_path / "home", target, args=("-Report",), hosts=f"HKCU:\\{key}", setup=setup, PIP_FIND_LINKS=str(packages))
        assert code == 0 and "下载" not in text and asked == ["/good"], text
    finally:
        subprocess.run([str(SYSTEM / "reg.exe"), "delete", f"HKCU\\{key}", "/f"], capture_output=True)


# ---------------------------------------------------------------- a folder that Windows protects


@pytest.fixture
def protected(tmp_path):
    """A folder like Program Files: this user may read it, and nothing else. As its owner they can open it, which stands in for consent."""
    folder = tmp_path / "Program Files (x86)"
    folder.mkdir()
    me = subprocess.run([str(SYSTEM / "whoami.exe"), "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, encoding="mbcs").stdout.rsplit('"', 2)[1]
    subprocess.run([str(SYSTEM / "icacls.exe"), str(folder), "/inheritance:r", "/grant", f"*{me}:(OI)(CI)RX"], check=True, capture_output=True)
    yield folder, me
    subprocess.run([str(SYSTEM / "icacls.exe"), str(folder), "/reset", "/t", "/c"], capture_output=True)


def copied(folder: Path, change) -> Path:
    """The program in another folder, with a changed setup.ps1."""
    shutil.copytree(SETUP.parent, folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    text = SETUP.read_text("utf-8-sig")
    assert text.count("$i.Verb = 'runas'") == 1
    (folder / "setup.ps1").write_text(change(text), "utf-8-sig")
    return folder / "setup.ps1"


def test_a_protected_folder_is_opened_for_this_user_only(tmp_path, protected, chinese, packages):
    folder, me = protected
    # Without the question, and with the owner's right to change the permissions instead of the administrator's.
    setup = copied(tmp_path / "new", lambda s: s.replace("$i.Verb = 'runas'", f"$i.Arguments = $i.Arguments.Replace('mkdir', '{SYSTEM}\\icacls.exe \"{folder}\" /grant *{me}:(AD) & mkdir')"))
    key = f"Software\\LiveSubTest{uuid.uuid4().hex[:8]}"
    try:
        code, text = run(tmp_path / "home", folder / "LiveSub", chinese, args=("-Report",), hosts=f"HKCU:\\{key}", setup=setup, PIP_FIND_LINKS=str(packages))
        assert code == 0 and "::step 目录受系统保护" in text, text
        assert registered(key)["path"] == str(folder / "LiveSub" / "livesub" / "host.bat")
        with pytest.raises(PermissionError):  # only that one folder was opened
            (folder / "other.txt").write_text("")
        (folder / "LiveSub" / "data" / "models").mkdir()
        # Chrome starts it in this way. It answers in Chrome's format, from a path with a space and brackets.
        ask = json.dumps({"type": "nothing"}).encode()
        done = subprocess.run(f'"{SYSTEM}\\cmd.exe" /d /c ""{folder}\\LiveSub\\livesub\\host.bat" chrome-extension://x/ --parent-window=0"',
                              input=len(ask).to_bytes(4, "little") + ask, capture_output=True, timeout=30, env=os.environ | {"USERPROFILE": str(tmp_path / "home")})
        assert "No module named" in json.loads(done.stdout[4:])["error"], done  # it runs; only the packages here are empty
    finally:
        subprocess.run([str(SYSTEM / "reg.exe"), "delete", f"HKCU\\{key}", "/f"], capture_output=True)


def test_no_consent(tmp_path, protected):
    folder, _ = protected
    setup = copied(tmp_path / "new", lambda s: s.replace("$i.Verb = 'runas'", "$i.FileName = 'C:\\none.exe'"))  # it does not start
    code, text = run(tmp_path / "home", folder / "LiveSub", args=("-Report",), setup=setup)
    assert code == 1 and "::error 未获得写入权限" in text and f"如 {folder.drive}\\LiveSub" in text and "::python" not in text
    setup.write_text(SETUP.read_text("utf-8-sig").replace("$i.Verb = 'runas'", "$i.Arguments = '/c exit'"), "utf-8-sig")  # it changes nothing
    code, text = run(tmp_path / "home", folder / "LiveSub", args=("-Report",), setup=setup)
    assert code == 1 and "::error 目录仍无写入权限" in text and not list(folder.iterdir())


def test_edge_and_chrome_share_host(computer, chinese):
    import winreg
    home, target, key, _, _, again = computer
    edge = f"Software\\LiveSubTest{uuid.uuid4().hex[:8]}"
    try:
        code, text = again(target, "-EdgeHosts", f"HKCU:\\{edge}")
        assert code == 0, text
        assert registered(edge) == registered(key)
        code, text = run(home, target, chinese, args=("-Check", "-Report", "-EdgeHosts", f"HKCU:\\{edge}"),
                         hosts=f"HKCU:\\{edge}Missing")
        assert code == 0 and json.loads(text.split("::check ")[1])["before"] == str(target), text
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, edge + "\\com.livesub.host")
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, edge)
        except OSError:
            pass
