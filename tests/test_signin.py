"""The viewer's own sign-in: for whom it is used, and where it must not turn up."""
import http.server
import threading

import pytest

from livesub import ffmpeg, logs, resolver, signin
from livesub.resolver import ResolveError, Source, resolve

MINE = [{"name": "sid", "value": "secret-of-the-viewer", "domain": ".example.com", "path": "/", "secure": True},
        {"name": "own", "value": "only-this-one-host", "domain": "www.example.com", "path": "/", "hostOnly": True},
        {"name": "cdn", "value": "signed-by-the-cdn", "domain": ".cdn.net", "path": "/v", "expirationDate": 4e9},
        {"name": "bad", "value": "a\r\nX: y", "domain": ".example.com", "path": "/"}, "nonsense"]


def test_whom_a_host_belongs_to():
    assert signin.site("https://live.video.example.com/a") == "example.com"
    assert signin.site("https://member.fanclub.co.jp") == "fanclub.co.jp" and signin.site("www.fanclub.jp") == "fanclub.jp"
    assert signin.site("http://127.0.0.1:80/") == "127.0.0.1" and signin.site("") == ""


def test_each_address_gets_its_own_cookies_only():
    jar = signin.jar(MINE)
    assert {c.name for c in jar} == {"sid", "own", "cdn"}
    assert signin.of(jar, "https://api.example.com/x") and not signin.of(jar, "https://example.org/")
    said = signin.lines(jar, ["https://media.cdn.net/v/a.m3u8"])
    assert said == "cdn=signed-by-the-cdn; path=/v; domain=.cdn.net;\r\n"
    assert "domain=example.com:8443;" in signin.lines(jar, ["https://example.com:8443/"])  # as ffmpeg compares them
    assert "sid" in signin.lines(jar, ["https://www.example.com/"]) and "sid" not in signin.lines(jar, ["http://www.example.com/"])  # it is a secure one


def test_cookies_are_never_logged():
    signin.jar(MINE)
    assert "secret-of-the-viewer" not in logs.clean("ffmpeg -cookies sid=secret-of-the-viewer; or just secret-of-the-viewer")


@pytest.fixture
def site(monkeypatch):
    """The plugins, which open what they are told to. Returns what they were asked with."""
    asked, opens = [], {}

    def plugin(name):
        def run(url, *a, mine=None, **k):
            asked.append((name, bool(list(mine or ()))))
            what = opens.get((name, bool(list(mine or ()))), "This video is for members only")
            if isinstance(what, str):
                raise ResolveError(what)
            return what
        return run

    monkeypatch.setattr(resolver, "_streamlink", lambda url, q, h, e, quick=False, form="", mine=None: plugin("streamlink")(url, mine=mine))
    monkeypatch.setattr(resolver, "_ytdlp", lambda url, q, kinds, mine=None: plugin("generic" if kinds == ["generic"] else "yt-dlp")(url, mine=mine))
    return asked, opens


FILM = Source(title="film", is_live=False, via="test", urls=["https://www.example.com/a.mp4"])


def test_the_account_is_used_only_where_it_does_not_work_without(site):
    asked, opens = site
    opens["yt-dlp", False] = opens["yt-dlp", True] = FILM
    assert resolve("https://www.example.com/watch", cookies=MINE).title == "film" and not any(mine for _, mine in asked)
    asked.clear()
    del opens["yt-dlp", False]
    assert resolve("https://www.example.com/watch", cookies=MINE).title == "film" and asked[-1] == ("yt-dlp", True)


@pytest.mark.parametrize("why", ["ERROR: Unsupported URL: x", "This live event will begin in 2 hours"])
def test_an_account_does_not_help_against_everything(site, why):
    asked, opens = site
    opens["yt-dlp", False] = opens["streamlink", False] = why
    with pytest.raises(ResolveError):
        resolve("https://www.example.com/watch", cookies=MINE)
    assert ("yt-dlp", True) not in asked


def test_strangers_are_told_to_sign_in(site):
    with pytest.raises(ResolveError, match="需要登录观看"):
        resolve("https://www.example.com/watch")
    with pytest.raises(ResolveError, match="开始播放"):
        resolve("https://www.example.com/watch", cookies=MINE)


@pytest.fixture
def members_only(tmp_path):
    """A server that shows its video to members: a playlist that is not called one, and pieces that are not called what they are."""
    import subprocess
    subprocess.run([ffmpeg.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=s=160x90:r=10:d=6", "-f", "lavfi", "-i", "sine=d=6", "-c:v", "libx264", "-g", "10", "-c:a", "aac", "-f", "hls",
                    "-hls_time", "2", "-hls_list_size", "0", "-hls_segment_filename", str(tmp_path / "p%d.ts"), str(tmp_path / "list.m3u8")], check=True)
    seen = []

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Cookie") or ""))
            member = "sid=member-number-one" in seen[-1][1]
            name = self.path.split("/")[-1].split("?")[0]
            body = (tmp_path / "list.m3u8").read_bytes().replace(b".ts", b".jpg") if name == "play" else (tmp_path / name.replace(".jpg", ".ts")).read_bytes() if ".jpg" in name else b"<html>"
            self.send_response(200 if member else 403)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()


def test_a_video_for_members_really_plays(members_only):
    from livesub.finding import Unplayable, attempt
    home, _ = members_only
    member = [{"name": "sid", "value": "member-number-one", "domain": "127.0.0.1", "path": "/", "hostOnly": True}]
    with pytest.raises(Unplayable, match="403"):
        attempt({"url": home + "/v/play?t=1"}, home + "/watch", None)
    item = attempt({"url": home + "/v/play?t=1", "headers": []}, home + "/watch", signin.jar(member))
    assert item["form"] == "hls"
    source = resolve(home + "/watch", media=[item], cookies=member)
    assert not source.is_live and source.form == "hls" and "member-number-one" in source.cookies
