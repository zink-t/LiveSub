"""Bilibili live rooms: asks the site's own API and probes every CDN node at once.

Several nodes are unreachable from some networks, and trying them one by one takes half a minute.
"""
from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from urllib.request import Request, urlopen

from . import about

log = logging.getLogger("livesub.bilibili")
API = "https://api.live.bilibili.com"
# Bilibili's own quality numbers. Visitors who are not signed in get 250 at most.
QN = {"原画": 10000, "1080p": 400, "720p": 250, "480p": 150, "360p": 80}
NAMES = {v: k for k, v in QN.items()}


def room_id(url: str) -> str:
    m = re.match(r"https?://live\.bilibili\.com/(?:blanc/|h5/)?(\d+)", url)
    return m[1] if m else ""


def _get(path: str, headers: dict) -> dict:
    with urlopen(Request(API + path, headers=headers), timeout=8) as r:
        data = json.load(r)
    if data.get("code"):
        raise ValueError(f"{data['code']} {data.get('message')}")
    return data.get("data") or {}


def _answers(url: str, headers: dict) -> bool:
    try:
        with urlopen(Request(url, headers=headers), timeout=5) as r:
            return r.status == 200 and bool(r.read(1))
    except (OSError, ValueError):
        return False


def fastest(urls: list[str], headers: dict, probe=_answers) -> str:
    """The most preferred URL that answers, giving better ones a second's grace over the quickest."""
    pool = ThreadPoolExecutor(max_workers=max(1, len(urls)))
    jobs = {pool.submit(probe, u, headers): i for i, u in enumerate(urls)}
    good, grace, pending = [], None, set(jobs)
    try:
        while pending:
            done, pending = wait(pending, timeout=None if grace is None else max(0, grace - time.time()), return_when=FIRST_COMPLETED)
            good += [jobs[j] for j in done if j.result()]
            if good:
                grace = grace or time.time() + 1.0
                if not any(jobs[j] < min(good) for j in pending) or time.time() >= grace:
                    break
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return urls[min(good)] if good else ""


def live(room: str, quality: str, ua: str) -> dict:
    """Returns {title, live, url, headers, quality, qualities}. `live` is 0 off air, 1 live, 2 replaying recordings."""
    headers = {"User-Agent": ua, "Referer": "https://live.bilibili.com/"}
    info = _get(f"/room/v1/Room/get_info?room_id={room}", headers)
    out = {"title": info.get("title") or "", "live": info.get("live_status"), "headers": headers, "url": "", "about": about.compose([
        ("标题", info.get("title")), ("分类", info.get("area_name")), ("标签", info.get("tags")), ("简介", info.get("description"))])}
    if out["live"] != 1:
        return out
    # Addresses may carry a short vanity number; the play API wants the real one.
    qn = QN.get(quality, 80 if quality == "worst" else 10000)
    data = _get(f"/xlive/web-room/v2/index/getRoomPlayInfo?room_id={info.get('room_id') or room}&protocol=0,1&format=0,1,2&codec=0&qn={qn}&platform=web&ptype=8", headers)
    streams = ((data.get("playurl_info") or {}).get("playurl") or {}).get("stream") or []
    urls, got, offered = [], 0, set()
    for stream in streams:
        for fmt in stream.get("format") or []:
            for codec in fmt.get("codec") or []:
                got = got or codec.get("current_qn") or 0
                offered |= set(codec.get("accept_qn") or [])
                urls += [u["host"] + codec["base_url"] + u["extra"] for u in codec.get("url_info") or []]
    out["url"] = fastest(urls, headers) if urls else ""
    out["quality"] = NAMES.get(got, "")
    # The API lists better pictures too, but silently serves strangers this one instead.
    top = max(got, 250)
    out["qualities"] = [NAMES[q] for q in sorted(offered, reverse=True) if q in NAMES and q <= top]
    log.info("room %s: %d addresses, using %s", room, len(urls), out["url"].split("/")[2] if out["url"] else "none")
    return out
