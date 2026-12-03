from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import io
import os
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

from PIL import Image, ImageGrab

from .config import MAX_CLIPBOARD_FILE_SYNC_BYTES

CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL

user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL

user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL

user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE

user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE

user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

user32.GetClipboardSequenceNumber.argtypes = []
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p

kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL

kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t

kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL

shell32.DragQueryFileW.argtypes = [
    wintypes.HANDLE,
    wintypes.UINT,
    wintypes.LPWSTR,
    wintypes.UINT,
]
shell32.DragQueryFileW.restype = wintypes.UINT


@dataclass
class ClipboardSnapshot:
    kind: Literal["text", "image", "file"]
    sha256: str
    text: Optional[str] = None
    image_bytes: Optional[bytes] = None
    file_path: Optional[Path] = None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_pil_image(img: Image.Image) -> str:
    """Hash normalized RGBA pixels so re-encoded PNGs of the same screenshot match."""
    rgba = img.convert("RGBA")
    header = f"{rgba.width}x{rgba.height}:".encode("ascii")
    return hashlib.sha256(header + rgba.tobytes()).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


class _ClipboardLock:
    """Context manager that retries OpenClipboard briefly if another app holds it."""

    def __init__(self, retries: int = 8, delay: float = 0.03) -> None:
        self.retries = retries
        self.delay = delay
        self.opened = False

    def __enter__(self) -> bool:
        for _ in range(self.retries):
            if user32.OpenClipboard(None):
                self.opened = True
                return True
            time.sleep(self.delay)
        return False

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.opened:
            user32.CloseClipboard()


class WindowsClipboard:
    """Thread-safe Windows clipboard reader/writer with echo-loop suppression."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_sequence: int = int(user32.GetClipboardSequenceNumber())
        self._suppressed_hashes: dict[str, float] = {}

    def get_sequence_number(self) -> int:
        return int(user32.GetClipboardSequenceNumber())

    def mark_suppressed(self, digest: str) -> None:
        """Prevent the watcher from re-broadcasting content we just wrote locally."""
        now = time.monotonic()
        with self._lock:
            self._suppressed_hashes = {
                k: exp for k, exp in self._suppressed_hashes.items() if exp > now
            }
            self._suppressed_hashes[digest] = now + 5.0

    def is_suppressed(self, digest: str) -> bool:
        now = time.monotonic()
        with self._lock:
            exp = self._suppressed_hashes.get(digest)
            if exp is not None and exp > now:
                return True
            self._suppressed_hashes.pop(digest, None)
            return False

    def consume_if_suppressed(self, digest: str) -> bool:
        return self.is_suppressed(digest)

    def read_snapshot(self) -> Optional[ClipboardSnapshot]:
        """Read current text, image/screenshot, or file (single small file) from clipboard."""
        has_dib = False
        with self._lock:
            self._last_sequence = self.get_sequence_number()

            if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                text = self._read_text_locked()
                if text:
                    return ClipboardSnapshot(
                        kind="text",
                        sha256=sha256_text(text),
                        text=text,
                    )

            has_dib = bool(user32.IsClipboardFormatAvailable(CF_DIB))

            # Only read CF_HDROP when no image bitmap is present (Snipping Tool can attach temp files)
            if not has_dib and user32.IsClipboardFormatAvailable(CF_HDROP):
                paths = self._read_hdrop_locked()
                if len(paths) == 1:
                    p = paths[0]
                    if p.is_file() and p.stat().st_size <= MAX_CLIPBOARD_FILE_SYNC_BYTES:
                        return ClipboardSnapshot(
                            kind="file",
                            sha256=sha256_file(p),
                            file_path=p,
                        )
                return None

        # ImageGrab opens/closes the clipboard internally, so call outside _ClipboardLock
        try:
            grabbed = ImageGrab.grabclipboard()
        except Exception:
            grabbed = None

        if isinstance(grabbed, Image.Image):
            pixel_digest = sha256_pil_image(grabbed)
            buf = io.BytesIO()
            grabbed.save(buf, format="PNG")
            png_bytes = buf.getvalue()
            return ClipboardSnapshot(
                kind="image",
                sha256=pixel_digest,
                image_bytes=png_bytes,
            )

        return None

    def _read_text_locked(self) -> Optional[str]:
        with _ClipboardLock() as ok:
            if not ok:
                return None
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)

    def _read_hdrop_locked(self) -> list[Path]:
        paths: list[Path] = []
        with _ClipboardLock() as ok:
            if not ok:
                return paths
            handle = user32.GetClipboardData(CF_HDROP)
            if not handle:
                return paths
            count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
            for i in range(count):
                length = shell32.DragQueryFileW(handle, i, None, 0)
                if length <= 0:
                    continue
                buf = ctypes.create_unicode_buffer(length + 1)
                shell32.DragQueryFileW(handle, i, buf, length + 1)
                if buf.value:
                    paths.append(Path(buf.value))
        return paths

    def write_text(self, text: str) -> bool:
        digest = sha256_text(text)
        self.mark_suppressed(digest)
        encoded = text.encode("utf-16-le") + b"\x00\x00"
        with self._lock:
            result = self._set_clipboard_bytes(CF_UNICODETEXT, encoded)
            self._last_sequence = self.get_sequence_number()
            return result

    def write_image_bytes(self, image_bytes: bytes) -> bool:
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                self.mark_suppressed(sha256_pil_image(img))
                rgb_img = img.convert("RGB")
                bmp_buf = io.BytesIO()
                rgb_img.save(bmp_buf, format="BMP")
                # CF_DIB is BMP without the 14-byte BITMAPFILEHEADER
                dib_data = bmp_buf.getvalue()[14:]
        except Exception:
            return False

        self.mark_suppressed(sha256_bytes(image_bytes))

        with self._lock:
            result = self._set_clipboard_bytes(CF_DIB, dib_data)
            self._last_sequence = self.get_sequence_number()
            return result

    def write_file_drop(self, file_path: Path) -> bool:
        if not file_path.exists():
            return False
        digest = sha256_file(file_path)
        self.mark_suppressed(digest)
        # DROPFILES struct: pFiles(I)=20, pt.x(i)=0, pt.y(i)=0, fNC(I)=0, fWide(I)=1
        header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
        abs_path = os.path.abspath(str(file_path))
        payload = header + abs_path.encode("utf-16-le") + b"\x00\x00\x00\x00"
        with self._lock:
            result = self._set_clipboard_bytes(CF_HDROP, payload)
            self._last_sequence = self.get_sequence_number()
            return result

    def _set_clipboard_bytes(self, fmt: int, data: bytes) -> bool:
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(data))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(hmem)

        with _ClipboardLock() as ok:
            if not ok:
                kernel32.GlobalFree(hmem)
                return False
            user32.EmptyClipboard()
            res = user32.SetClipboardData(fmt, hmem)
            if not res:
                kernel32.GlobalFree(hmem)
                return False
            return True
