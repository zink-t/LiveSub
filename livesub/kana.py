"""How Japanese words written in kanji are read. Windows has a function for this where Japanese is among its languages. For
other computers the installer brings along Janome, a dictionary, which knows fewer names. Without either there are no readings,
and only what is in kana can be compared by its sound."""
from __future__ import annotations

import ctypes
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from ctypes import POINTER, byref, c_uint32, c_void_p, c_wchar_p
from functools import lru_cache

log = logging.getLogger("livesub.kana")
NAME = "Windows.Globalization.JapanesePhoneticAnalyzer"
STATICS = "{88AB9E90-93DE-41B2-B4D5-8EDB227FD1C2}"
MOST = 100  # letters per call; it takes no more
HIRAGANA = {c: c - 0x60 for c in range(0x30A1, 0x30F7)}


def _call(obj: c_void_p, slot: int, *args) -> None:
    """Calls a method by its place in the table of the object. The first six belong to every object of this kind."""
    table = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    kinds = [c_uint32 if isinstance(a, int) else c_void_p for a in args]
    if (code := ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, *kinds)(table[slot])(obj, *args)) < 0:
        raise OSError(f"0x{code & 0xFFFFFFFF:08X}")


def _release(obj: c_void_p) -> None:
    ctypes.WINFUNCTYPE(c_uint32, c_void_p)(ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents[2])(obj)


class _Reader:
    """Lives on a thread of its own, since the function only answers to the kind of thread that is set up here."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(1, "kana")
        self.factory = c_void_p()
        self.windows = sys.platform == "win32"
        self.janome = None
        self.gone = False

    def _string(self, text: str) -> c_void_p:
        out = c_void_p()
        self.os.WindowsCreateString(text, len(text.encode("utf-16-le")) // 2, byref(out))
        return out

    def _open(self) -> None:
        self.os = os = ctypes.WinDLL("combase")
        os.WindowsCreateString.argtypes = [c_wchar_p, c_uint32, POINTER(c_void_p)]
        os.WindowsGetStringRawBuffer.argtypes, os.WindowsGetStringRawBuffer.restype = [c_void_p, c_void_p], c_wchar_p
        os.WindowsDeleteString.argtypes = [c_void_p]
        os.RoGetActivationFactory.argtypes = [c_void_p, c_void_p, POINTER(c_void_p)]
        os.RoInitialize(0)
        iid, name = (ctypes.c_byte * 16)(), self._string(NAME)
        ctypes.oledll.ole32.IIDFromString(STATICS, byref(iid))
        code = os.RoGetActivationFactory(name, byref(iid), byref(self.factory))
        os.WindowsDeleteString(name)
        if code < 0:
            raise OSError(f"0x{code & 0xFFFFFFFF:08X}")

    def _words(self, text: str) -> tuple[tuple[str, str], ...]:
        if not self.factory:
            self._open()
        given, rows, size, out = self._string(text), c_void_p(), c_uint32(), []
        try:
            _call(self.factory, 6, given, byref(rows))
        finally:
            self.os.WindowsDeleteString(given)
        _call(rows, 7, byref(size))
        for i in range(size.value):
            row, pair = c_void_p(), []
            _call(rows, 6, i, byref(row))
            for slot in (6, 7):  # as it is written, as it is read
                part = c_void_p()
                _call(row, slot, byref(part))
                pair.append(self.os.WindowsGetStringRawBuffer(part, None) or "")
                self.os.WindowsDeleteString(part)
            _release(row)
            out.append((pair[0], pair[1]))
        _release(rows)
        return tuple(out)

    def _look_up(self, text: str) -> tuple[tuple[str, str], ...]:
        """The same from Janome. What it does not know stays as it is written, and the words together are always the whole text."""
        if not self.janome:
            from janome.tokenizer import Tokenizer

            self.janome = Tokenizer()
        out, at = [], 0
        for word in self.janome.tokenize(text):
            start = text.index(word.surface, at)
            if start > at:
                out.append((text[at:start], text[at:start]))
            out.append((word.surface, (word.surface if word.reading == "*" else word.reading).translate(HIRAGANA)))
            at = start + len(word.surface)
        return (*out, (text[at:], text[at:])) if text[at:] else tuple(out)

    def __call__(self, text: str) -> tuple[tuple[str, str], ...]:
        if self.gone or not text.strip():
            return ()
        if self.windows:
            try:
                return self.pool.submit(self._words, text[:MOST]).result(5)
            except (OSError, AttributeError, ValueError, TimeoutError) as e:
                log.info("no readings from Windows: %r", e)
                self.windows = False
                self.pool = ThreadPoolExecutor(1, "kana")  # the old thread may still be waiting for Windows
        try:
            return self.pool.submit(self._look_up, text[:MOST]).result(30)  # the dictionary has to be read from the disk first
        except (ImportError, OSError, ValueError, TimeoutError) as e:
            log.warning("no readings on this computer: %r", e)
            self.gone = True
            return ()


words = lru_cache(2000)(_Reader())  # the words of a line, each with its reading in hiragana. Empty where nothing can tell
