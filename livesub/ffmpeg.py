"""Locates ffmpeg and builds its command lines."""
from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator


def _find() -> str:
    if os.environ.get("LIVESUB_FFMPEG"):
        return os.environ["LIVESUB_FFMPEG"]
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        found = shutil.which("ffmpeg")
        if found:
            return found
        raise RuntimeError("未找到 ffmpeg，请重新运行 install.bat")


FFMPEG = _find()
VIDEO_LINE = re.compile(r"Stream #0:\d+.*?: Video: (\w+)")
DEEP = re.compile(r"Video: h264 .*?yuvj?4(?:\d\dp1\d|[24]{2}p)")  # more shades or colours than graphics cards decode, common in anime files
DURATION = re.compile(r"Duration: (\d+):(\d+):([\d.]+)")

# What each container can carry to the browser without re-encoding.
TS_CODECS = {"h264", "h264 deep", "hevc"}
MP4_CODECS = {"h264", "hevc", "av1", "vp9"}


def plan_video(codec: str, caps: dict) -> tuple[str, bool]:
    """Returns (segment type, needs transcoding) for a source video codec."""
    if codec in ("hevc", "av1", "vp9", "h264 deep") and not caps.get(codec, False):
        return "mpegts", True
    if codec in TS_CODECS:
        return "mpegts", False
    if codec in MP4_CODECS:
        return "fmp4", False
    return "mpegts", True


def family(codec: str) -> str:
    """Maps RFC 6381 names ("avc1.64002a") and ffmpeg names to one vocabulary."""
    head = codec.lower().split(".")[0]
    return {"avc1": "h264", "avc3": "h264", "hev1": "hevc", "hvc1": "hevc", "av01": "av1", "vp09": "vp9"}.get(head, head)


def build(*, urls: list[str], headers: dict, cookies: str = "", form: str = "", piped: bool, live: bool,
          segment_type: str = "mpegts", transcode: bool = False, start: float = 0.0, quick: bool = False, silent: bool = False,
          own: bool = False) -> list[str]:
    """One process, one clock: HLS for the picture and raw PCM on stdout for recognition.

    The audio passes through a single resampler that pads gaps with silence and starts at
    timestamp 0, so sample N of the PCM is always at N/16000 s of the HLS timeline.
    With `start`, a recording is read from there and the files keep the recording's own time,
    although the picture begins at the key frame before it: sample 0 is at exactly `start`.
    With `quick` a live stream is cut every second, not only at key frames, which can be five seconds and more apart: until such
    a piece is complete, nothing of it could be played. `key_frame` then tells where playing can begin.
    `silent`: nobody will watch, so there is only the PCM. `own`: it is a file of the viewer, see files.py.
    Output names are relative: the process must run inside the run's own directory.
    """
    cmd = [FFMPEG, "-hide_banner", "-nostdin" if not piped else "-y", "-loglevel", "info", "-nostats"]
    if silent:
        urls = urls[-1:]  # where picture and sound come separately, the sound is the last
    if start > 0:
        cmd += ["-copyts", "-start_at_zero"]
    if piped:
        cmd += ["-fflags", "+genpts+discardcorrupt", "-i", "pipe:0"]
    else:
        for url in urls:
            cmd += ["-fflags", "+genpts+discardcorrupt"]
            if url.startswith("http"):
                hdr = {k: v for k, v in headers.items() if k.lower() != "user-agent"}
                ua = next((v for k, v in headers.items() if k.lower() == "user-agent"), None)
                if ua:
                    cmd += ["-user_agent", ua]
                if hdr:
                    cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in hdr.items())]
                cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5", "-rw_timeout", "60000000" if own else "20000000"]
                if own:
                    cmd += ["-http_proxy", "none"]  # whatever proxy Windows is told to use, it is not for this
                if cookies:
                    cmd += ["-cookies", cookies]
                if form == "hls":  # a playlist in disguise, whose pieces are called anything, too. It may still name nothing on this computer.
                    cmd += ["-f", "hls", "-allowed_extensions", "ALL", "-allowed_segment_extensions", "ALL", "-extension_picky", "0",
                            "-protocol_whitelist", "http,https,httpproxy,tcp,tls,crypto,data"]
                if ".m3u8" in url and live:
                    cmd += ["-live_start_index", "-6"]
                elif not live and not own and not form and not re.search(r"\.(m3u8|mpd)\b", url):
                    # Some servers, one of Bilibili's for example, refuse requests for a whole file.
                    cmd += ["-request_size", "5000000", "-multiple_requests", "1"]
            if start > 0:
                cmd += ["-ss", f"{start:.3f}"]
            cmd += ["-i", url]
    audio_in = "1:a:0" if len(urls) > 1 else "0:a:0"
    if silent:
        return cmd + ["-filter_complex", f"[{audio_in}]aresample=48000,aresample=48000:async=1:first_pts={round(start * 48000)},aresample=16000,"
                      "aformat=sample_fmts=s16:channel_layouts=mono[pcm]", "-map", "[pcm]", "-f", "s16le", "-flush_packets", "1", "pipe:1"]
    cmd += [
        "-filter_complex",
        # first_pts counts in samples of the input, hence the resampling before it.
        f"[{audio_in}]aresample=48000,aresample=48000:async=1:first_pts={round(start * 48000)},asplit=2[hls][raw];"
        "[raw]aresample=16000,aformat=sample_fmts=s16:channel_layouts=mono[pcm]",
        "-map", "0:V:0?", "-map", "[hls]",
    ]
    if transcode:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-bf", "0",
                "-force_key_frames", f"expr:gte(t,{start:.3f}+n_forced*{1 if quick else 2})"]
    else:
        cmd += ["-c:v", "copy"]
    ext = "ts" if segment_type == "mpegts" else "m4s"
    cmd += ["-c:a", "aac", "-b:a", "160k", "-ac", "2", "-max_muxing_queue_size", "4096"]
    if segment_type == "mpegts":
        # Without this the TS muxer shifts all timestamps by 1.4 s.
        cmd += ["-muxdelay", "0", "-muxpreload", "0"]
    elif start > 0:
        # Otherwise picture and sound both count from 0, although the picture begins earlier.
        cmd += ["-hls_segment_options", "movflags=+frag_discont"]
    anywhere = quick and not transcode and segment_type == "mpegts"  # of other files it is not known where their key frames are
    cmd += [
        "-f", "hls", "-hls_time", "1" if quick else "2", "-hls_list_size", "30",
        "-hls_segment_type", segment_type, "-hls_flags", "split_by_time+temp_file" if anywhere else "independent_segments+temp_file",
        "-hls_segment_filename", f"%06d.{ext}", "ffmpeg.m3u8",
        "-map", "[pcm]", "-f", "s16le", "-flush_packets", "1", "pipe:1",
    ]
    return cmd


def _pictures(data: bytes) -> Iterator[tuple[int, int, bool]]:
    """Where pictures begin in a piece of MPEG-TS: the packet, the header in it, and whether playing can start there."""
    for i in range(0, len(data) - 187, 188):
        if data[i] == 0x47 and data[i + 1] & 0x40:
            extra = data[i + 4] + 1 if data[i + 3] & 0x20 else 0
            at = i + 4 + extra
            if data[at : at + 3] == b"\0\0\1" and 0xE0 <= data[at + 3] <= 0xEF and data[at + 7] & 0x80:  # video, with a time
                key = extra > 1 and bool(data[i + 5] & 0x40)
                if key:  # some pictures have the mark for no reason: they depend on others and come without settings
                    kinds = [u[0] & 31 for u in data[at + 9 + data[at + 8] : i + 188].split(b"\0\0\1")[1:] if u]
                    key = 1 not in kinds or 7 in kinds
                yield i, at, key


def _shown(data: bytes, at: int) -> float:
    p = data[at + 9 : at + 14]
    pts = (p[0] >> 1 & 7) << 30 | p[1] << 22 | p[2] >> 1 << 15 | p[3] << 7 | p[4] >> 1
    return (pts - (1 << 33) if pts >> 32 else pts) / 90000


def key_frame(data: bytes, marked: bool = True) -> float | None:
    """The time of the first key frame in a piece of MPEG-TS, on the clock of the file. Of the first picture at all without `marked`."""
    return next((_shown(data, at) for _, at, key in _pictures(data) if key or not marked), None)


def last_shown(data: bytes) -> float | None:
    """When the pictures of a piece are over. ffmpeg goes by the order they are decoded in, which is up to a third of a second off."""
    times = sorted(_shown(data, at) for _, at, _ in _pictures(data))
    if len(times) < 2:
        return None
    steps = sorted(b - a for a, b in zip(times, times[1:]))
    return times[-1] + steps[len(steps) // 2]


def carry(data: bytes, tail: bytes) -> tuple[bytes, bytes]:
    """Hands a key frame close to the end of a piece, and what follows it, on to the next one. Browsers do not begin well with the last few
    pictures of a piece, and where key frames come every few pieces, all of them can lie there. `tail` is what the piece before handed on."""
    if tail:
        begins = (i for i in range(0, len(data) - 187, 188) if data[i + 1] & 0x40 and data[i + 4 + (data[i + 4] + 1 if data[i + 3] & 0x20 else 0) :][:3] == b"\0\0\1")
        i = next(begins, len(data))
        data = data[:i] + tail + data[i:]
    pictures = list(_pictures(data))
    if len(pictures) < 3:
        return data, b""
    times = [_shown(data, at) for _, at, _ in pictures]  # not in order where pictures refer to later ones
    cut = next((i for (i, _, key), t in list(zip(pictures, times))[1:] if key and max(times) - 0.4 < t > min(times) + 0.5), None)
    if cut is None:
        return data, b""
    stays, goes, begun = [data[:cut]], [], set()
    for i in range(cut, len(data) - 187, 188):
        track = (data[i + 1] & 0x1F, data[i + 2])
        if data[i + 1] & 0x40:
            begun.add(track)
        (goes if track in begun else stays).append(data[i : i + 188])  # sound that began before stays in one piece
    return b"".join(stays), b"".join(goes)


def with_settings(data: bytes, known: bytes) -> tuple[bytes, bytes]:
    """Repeats the settings of the picture (SPS and PPS), which come with key frames only, at the start of a piece that begins between two.
    Otherwise hls.js, having begun with such a piece after a jump, starts over at the next key frame and drops the pictures before it.
    `known` are the settings before this piece. Returns the piece and the settings after it."""
    pictures = list(_pictures(data))
    now = known
    for i, at, key in reversed(pictures):
        if key:
            body, j = data[at + 9 + data[at + 8] : i + 188], i + 188
            while len(body) < 2000 and j < len(data) - 187:
                if data[j + 1] & 0x1F == data[i + 1] & 0x1F and data[j + 2] == data[i + 2]:
                    if data[j + 1] & 0x40:
                        break
                    body += data[j + 4 + (data[j + 4] + 1 if data[j + 3] & 0x20 else 0) : j + 188]
                j += 188
            units = [u.rstrip(b"\0") for u in body.split(b"\0\0\1")[1:-1]]
            hevc = any(u[:2] == b"\x42\1" for u in units)
            now = b"".join(b"\0\0\0\1" + u for u in units if u and (u[0] in (0x40, 0x42, 0x44) if hevc else u[0] & 31 in (7, 8))) or known
            break
    if not pictures or pictures[0][2] or not known:
        return data, now
    i, at, _ = pictures[0]
    head = bytearray(data[at : at + 9 + data[at + 8]])
    if size := int.from_bytes(head[4:6], "big"):
        head[4:6] = (size + len(known) if size + len(known) < 65536 else 0).to_bytes(2, "big")
    body = data[at + len(head) : i + 188]
    mark = 6 if body[:5] == b"\0\0\0\1\x09" else 7 if body[:6] == b"\0\0\0\1\x46\1" else 0  # stays in front
    load = bytes(head) + body[:mark] + known + body[mark:]
    room = i + 188 - at
    packets = [data[i:at] + load[:room]]
    for k in range(room, len(load), 184):
        part = load[k : k + 184]
        fill = 184 - len(part)
        pad = b"" if not fill else b"\0" if fill == 1 else bytes([fill - 1, 0]) + b"\xff" * (fill - 2)
        packets.append(bytes([0x47, data[i + 1] & 0x1F, data[i + 2], data[i + 3] & 0x0F | (0x30 if fill else 0x10)]) + pad + part)
    return data[:i] + b"".join(packets) + data[i + 188 :], now
