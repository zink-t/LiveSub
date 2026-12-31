"""The sign-in of the viewer to the site that is opened, as their own browser holds it, for what only members may watch.

The player page sends the cookies of that one site along with its address. They are kept in memory only, are never logged, and every
request gets only those that a browser would send there, too. What they open is what the viewer can watch in the browser anyway.
"""
from __future__ import annotations

import re
import time
from http.cookiejar import Cookie, CookieJar
from urllib.parse import urlsplit

from . import logs

MOST = 800  # of one site and those that its video comes from
SHARED = re.compile(r"^(co|com|net|org|ne|or|ac|ed|go|gov|edu)\.[a-z]{2}$")  # what comes before these belongs to the site as well


def site(address: str) -> str:
    """The part of a host's name that its owner has registered, of an address or of the host alone."""
    host = (urlsplit(address).hostname or "" if "//" in address else address).lower().strip(".")
    if re.fullmatch(r"[\d.]+|.*:.*", host):
        return host
    parts = host.split(".")
    return ".".join(parts[-3 if SHARED.match(".".join(parts[-2:])) else -2 :])


def jar(cookies: list | None) -> CookieJar:
    """What Chrome gives, for those who ask in Python."""
    out, kept = CookieJar(), []
    for c in [x for x in cookies or [] if isinstance(x, dict)][:MOST]:
        name, value, domain, path = (str(c.get(k) or "") for k in ("name", "value", "domain", "path"))
        if not domain or re.search(r"[\r\n;]", name + value + domain + path):
            continue
        ends = c.get("expirationDate")
        alone = bool(c.get("hostOnly"))
        out.set_cookie(Cookie(version=0, name=name, value=value, port=None, port_specified=False, domain=domain, domain_specified=not alone,
                              domain_initial_dot=domain.startswith("."), path=path or "/", path_specified=True, secure=bool(c.get("secure")),
                              expires=int(ends) if isinstance(ends, (int, float)) else None, discard=ends is None, comment=None, comment_url=None, rest={}))
        kept.append(value)
    logs.hush(kept)
    return out


def of(cookies: CookieJar | None, address: str) -> bool:
    """Whether the viewer has anything from that site."""
    home = site(address)
    return any(site(c.domain) == home for c in cookies or ())


def lines(cookies: CookieJar | None, urls: list[str]) -> str:
    """Those that these addresses may get, one Set-Cookie value per line. ffmpeg sends each only where it belongs, which it tells by the end
    of the host's name: ".a.com" is not the end of "a.com" to it, and a port that is not the usual one counts as part of the name."""
    homes, plain = {site(u): urlsplit(u) for u in urls}, any(u.startswith("http:") for u in urls)
    out = []
    for c in cookies or ():
        if not (home := homes.get(site(c.domain))) or plain and c.secure or c.is_expired(time.time()):
            continue
        name = c.domain.lstrip(".") if home.hostname == c.domain.lstrip(".") else c.domain
        port = f":{home.port}" if home.port not in (None, 80 if home.scheme == "http" else 443) else ""
        out.append(f"{c.name}={c.value}; path={c.path}; domain={name}{port};\r\n")
    return "".join(out)
