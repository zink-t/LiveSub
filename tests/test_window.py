"""The window of the installer, loaded without being shown, and what keeps its files readable for Windows PowerShell."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SCRIPTS = [ROOT / "setup.ps1", ROOT / "installer" / "window.ps1", ROOT / "installer" / "open.ps1"]
windows = pytest.mark.skipif(sys.platform != "win32", reason="the installer is for Windows")


def test_files_that_windows_reads():
    for f in SCRIPTS:  # without the mark Windows PowerShell takes the Chinese text for another encoding
        assert f.read_bytes().startswith(b"\xef\xbb\xbf"), f.name
    for f in (ROOT / "install.bat", ROOT / "livesub" / "host.bat"):
        assert f.read_bytes().isascii() and b"\n" not in f.read_bytes().replace(b"\r\n", b""), f.name


def test_every_control_that_is_used_exists():
    names = set(re.findall(r'x:Name="(\w+)"', (ROOT / "installer" / "window.xaml").read_text("utf-8")))
    used = set(re.findall(r"\$ui\.(\w+)", (ROOT / "installer" / "window.ps1").read_text("utf-8-sig")))
    assert used <= names, used - names


def ask(script: str) -> dict:
    """Runs this in the loaded window; what it puts into $out comes back."""
    code = f"$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; . '{ROOT}\\installer\\window.ps1' -Load; $out = [ordered]@{{}}\n" \
           "$new = [pscustomobject]@{ python = 'C:\\p.exe'; version = '3.12.3'; gpu = ''; chrome = 'C:\\c.exe'; before = ''; own = $false; data = ''; japanese = $true }\n" \
           f"{script}\n[Console]::Out.WriteLine('OUT' + ($out | ConvertTo-Json -Compress -Depth 4))"
    done = subprocess.run(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand", __import__("base64").b64encode(code.encode("utf-16-le")).decode()],
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    text = done.stdout.decode("utf-8", "replace")
    assert "OUT" in text, text + done.stderr.decode("utf-8", "replace")
    return json.loads(text[text.index("OUT") + 3:].splitlines()[0])


@windows
def test_the_first_page():
    out = ask("""
$said = { ($ui.Found.Children | ForEach-Object { ($_.Children | Where-Object { $_ -is [Windows.Controls.TextBlock] } | ForEach-Object Text) -join ' ' }) -join '|' }
Show-Facts $new; $out.fresh = & $said; $out.can = $ui.Install.IsEnabled; $out.place = $ui.Place.Text; $out.title = $ui.ChooseTitle.Text; $out.room = $ui.Room.Text
$ui.Place.Text = 'LiveSub'; $out.odd = $ui.Wrong.Text; $out.oddCan = $ui.Install.IsEnabled; $ui.Place.Text = ''; $out.emptyCan = $ui.Install.IsEnabled; $ui.Place.Text = $out.place
$x = $new.PSObject.Copy(); $x.python = ''; Show-Facts $x; $out.get = & $said; $out.getCan = $ui.Install.IsEnabled
$x = $new.PSObject.Copy(); $x.data = 'C:\\Users\\x\\.livesub'; $x.before = 'D:\\old'; Show-Facts $x; $out.kept = $ui.Room.Text; $out.keptChange = $ui.Place.IsEnabled
$x.own = $true; Show-Facts $x; $out.own = $ui.Place.Text; $out.ownChange = $ui.Place.IsEnabled; $out.button = $ui.Install.Content
$out.sub = (Get-Place $env:SystemRoot), (Get-Place 'D:\\'), (Get-Place 'D:\\x\\LiveSub\\')
""")
    assert out["can"] and out["place"].endswith("LiveSub") and "3.12.3" in out["fresh"] and "未检测到 NVIDIA" in out["fresh"] and "0.6 GB" in out["room"]
    assert out["title"].endswith(json.loads((ROOT / "extension" / "manifest.json").read_text("utf-8"))["version"])
    assert out["odd"] and not out["oddCan"] and not out["emptyCan"]
    assert "未检测到 Python，安装时将自动下载" in out["get"] and out["getCan"]
    assert ".livesub" in out["kept"] and out["keptChange"]
    assert out["own"] == "D:\\old" and not out["ownChange"] and out["button"] == "更新"
    assert out["sub"][0].endswith("\\LiveSub") and out["sub"][1:] == ["D:\\LiveSub", "D:\\x\\LiveSub"]


@windows
def test_a_place_that_windows_protects(tmp_path):
    out = ask(f"""
Show-Facts $new
$ui.Place.Text = "$env:SystemRoot\\System32\\new\\LiveSub"; $out.guarded = $ui.Room.Text; $out.can = $ui.Install.IsEnabled
$ui.Place.Text = '{tmp_path}\\x\\LiveSub'; $out.open = $ui.Room.Text
$out.drive = Test-Open 'Q:\\nowhere\\LiveSub'
""")
    if __import__("ctypes").windll.shell32.IsUserAnAdmin():
        pytest.skip("an administrator may write there")
    assert "受系统保护" in out["guarded"] and "“安装”" in out["guarded"] and out["can"]
    assert "受系统保护" not in out["open"] and "本地模型" in out["open"] and out["drive"]


@windows
def test_progress_failure_and_the_last_step(tmp_path):
    out = ask(f"""
$script:facts = $new; $script:target = 'D:\\LiveSub'; Show-Page Work
Read-Progress python ''; Read-Progress file 'Python'; Read-Progress bytes '7000000 14000000'; $out.python = $ui.Doing.Text; $out.fetched = $go.bar; Read-Progress total 1000; Read-Progress file 'nvidia_cudnn_cu12 698 MB'; Read-Progress bytes '250 500'; $out.quarter = $go.bar
Read-Progress bytes '500 500'; Read-Progress file 'x 1 MB'; Read-Progress bytes '500 500'; $out.all = $go.bar; Read-Progress unpack ''; $out.stage = $go.stage
$script:job = @{{ out = @{{ IsCompleted = $false }} }}; 1..3000 | ForEach-Object {{ Step-Window }}; $out.waiting = $go.bar; $script:job = $null
Read-Progress error 'one / two'; Complete-Install 1 ''; $out.title = $ui.WorkTitle.Text; $out.why = $ui.WorkSub.Text; $out.retry = "$($ui.Retry.Visibility)"
$go.stage = 0; $go.error = 'place'; Complete-Install 1 ''; $out.back = $page; $out.wrong = $ui.Wrong.Text
$go.error = ''; Read-Progress done 'D:\\LiveSub|{tmp_path}'; Complete-Install 0 ''; $out.then = $page; $out.top = $window.Topmost; 1..10 | ForEach-Object {{ Step-Window }}; $out.still = $page
[IO.File]::WriteAllText('{tmp_path}\\server.json', ''); 1..10 | ForEach-Object {{ Step-Window }}; $out.seen = $page; $out.text = $ui.EndText.Text; $out.topAfter = $window.Topmost
Show-First paste; $out.paste = $ui.First.Text
""")
    assert out["python"] == "正在下载 Python（7/14 MB）" and 0.05 < out["fetched"] < 0.1
    assert abs(out["quarter"] - (0.1 + 0.72 * 0.25)) < 1e-6 and abs(out["all"] - 0.82) < 1e-6 and out["stage"] == 2
    assert 0.9 < out["waiting"] < 0.97
    assert out["title"] == "安装失败" and out["why"] == "one\ntwo" and out["retry"] == "Visible"
    assert out["back"] == "Choose" and out["wrong"] == "place"
    assert out["then"] == out["still"] == "Drag" and out["top"] and out["seen"] == "End" and "已在 Chrome 中打开" in out["text"] and not out["topAfter"]
    assert "chrome://extensions" in out["paste"] and (tmp_path / "install.log").exists()


@windows
def test_edge_only_and_browser_choice():
    out = ask(r"""
$edge = [pscustomobject]@{ python = 'C:\p.exe'; version = '3.12.3'; gpu = ''; chrome = ''; edge = 'C:\msedge.exe'; preferEdge = $false; before = ''; own = $false; data = ''; japanese = $true }
Show-Facts $edge
$out.only = $browserExe; $out.can = $ui.Install.IsEnabled
$out.message = ($ui.Found.Children | ForEach-Object { $_.Children | Where-Object { $_ -is [Windows.Controls.TextBlock] } | ForEach-Object Text }) -join ' '
$edge.chrome = 'C:\chrome.exe'
Show-Facts $edge; $out.chrome = $browserExe
$edge.preferEdge = $true
Show-Facts $edge; $out.preferred = $browserExe
$edgeChoice.IsChecked = $false; Select-Browser; $out.switched = $browserExe
$edgeChoice.IsChecked = $true; $script:target = 'D:\LiveSub'; Show-Drag; Show-First paste
$out.title = $ui.DragTitle.Text; $out.address = $ui.First.Text; $out.folder = $ui.Second.Text
""")
    assert out["only"] == out["preferred"] == r"C:\msedge.exe" and out["can"]
    assert "Microsoft Edge" in out["message"] and "Chrome" not in out["message"]
    assert out["switched"] == out["chrome"] == r"C:\chrome.exe"
    assert "Edge" in out["title"] and "edge://extensions" in out["address"] and r"D:\LiveSub\extension" in out["folder"]
