from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path
from typing import Optional

from PIL import Image

from .clipboard_base import (
    ClipboardSnapshot,
    SuppressionMixin,
    sha256_bytes,
    sha256_file,
    sha256_pil_image,
    sha256_text,
)
from .config import MAX_CLIPBOARD_FILE_SYNC_BYTES

try:
    import AppKit  # type: ignore[import-not-found]
    import Foundation  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - non-macOS environments
    AppKit = None
    Foundation = None


class MacClipboard(SuppressionMixin):
    """Thread-safe macOS NSPasteboard reader/writer with pbcopy/pbpaste fallback."""

    def __init__(self) -> None:
        super().__init__()
        self._fallback_seq: int = 0
        self._last_pbpaste_hash: Optional[str] = None
        self._last_sequence: int = self.get_sequence_number()

    def get_sequence_number(self) -> int:
        if AppKit is not None:
            try:
                return int(AppKit.NSPasteboard.generalPasteboard().changeCount())
            except Exception:
                pass

        # Fallback sequence tracking via pbpaste when PyObjC is unavailable
        try:
            res = subprocess.run(
                ["pbpaste"],
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            digest = sha256_bytes(res.stdout)
            if digest != self._last_pbpaste_hash:
                self._last_pbpaste_hash = digest
                self._fallback_seq += 1
        except Exception:
            pass
        return self._fallback_seq

    def read_snapshot(self) -> Optional[ClipboardSnapshot]:
        """Read current text, image/screenshot, or single Finder file from pasteboard."""
        with self._lock:
            self._last_sequence = self.get_sequence_number()
            if AppKit is not None:
                snap = self._read_nspasteboard()
                if snap is not None:
                    return snap
                return None

        # Minimal fallback using pbpaste for plain UTF-8 text
        try:
            res = subprocess.run(
                ["pbpaste"],
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                text = res.stdout.decode("utf-8", errors="replace")
                if text:
                    return ClipboardSnapshot(
                        kind="text",
                        sha256=sha256_text(text),
                        text=text,
                    )
        except Exception:
            pass
        return None

    def _read_nspasteboard(self) -> Optional[ClipboardSnapshot]:
        pb = AppKit.NSPasteboard.generalPasteboard()
        types = set(pb.types() or [])

        # Check Finder file URLs first when no raw bitmap image is present, or if copied from Finder
        file_url_type = getattr(AppKit, "NSPasteboardTypeFileURL", "public.file-url")
        png_type = getattr(AppKit, "NSPasteboardTypePNG", "public.png")
        tiff_type = getattr(AppKit, "NSPasteboardTypeTIFF", "public.tiff")
        string_type = getattr(AppKit, "NSPasteboardTypeString", "public.utf8-plain-text")

        # When Finder copies a file, it often includes the filename string as NSPasteboardTypeString too.
        # Prefer file URLs unless a raw screenshot image exists without a real file backing.
        has_image = png_type in types or tiff_type in types
        if not has_image and (file_url_type in types or "NSFilenamesPboardType" in types):
            paths = self._read_file_urls(pb)
            if len(paths) == 1:
                p = paths[0]
                if p.is_file() and p.stat().st_size <= MAX_CLIPBOARD_FILE_SYNC_BYTES:
                    return ClipboardSnapshot(
                        kind="file",
                        sha256=sha256_file(p),
                        file_path=p,
                    )
            if paths:
                return None

        if string_type in types:
            text = pb.stringForType_(string_type)
            if text:
                text_str = str(text)
                return ClipboardSnapshot(
                    kind="text",
                    sha256=sha256_text(text_str),
                    text=text_str,
                )

        if has_image:
            raw_data = pb.dataForType_(png_type) or pb.dataForType_(tiff_type)
            if raw_data is not None:
                try:
                    raw_bytes = bytes(raw_data)
                    with Image.open(io.BytesIO(raw_bytes)) as img:
                        pixel_digest = sha256_pil_image(img)
                        buf = io.BytesIO()
                        img.save(buf, format="PNG")
                        png_bytes = buf.getvalue()
                    return ClipboardSnapshot(
                        kind="image",
                        sha256=pixel_digest,
                        image_bytes=png_bytes,
                    )
                except Exception:
                    return None

        return None

    def _read_file_urls(self, pb) -> list[Path]:
        paths: list[Path] = []
        if Foundation is not None:
            try:
                urls = pb.readObjectsForClasses_options_(
                    [Foundation.NSURL],
                    {AppKit.NSPasteboardURLReadingFileURLsOnlyKey: True},
                )
                if urls:
                    for url in urls:
                        if url.isFileURL() and url.path():
                            paths.append(Path(str(url.path())))
                    if paths:
                        return paths
            except Exception:
                pass

        try:
            plist = pb.propertyListForType_("NSFilenamesPboardType")
            if plist:
                for entry in plist:
                    paths.append(Path(str(entry)))
        except Exception:
            pass
        return paths

    def write_text(self, text: str) -> bool:
        digest = sha256_text(text)
        self.mark_suppressed(digest)
        with self._lock:
            if AppKit is not None:
                try:
                    pb = AppKit.NSPasteboard.generalPasteboard()
                    pb.clearContents()
                    string_type = getattr(AppKit, "NSPasteboardTypeString", "public.utf8-plain-text")
                    ok = bool(pb.setString_forType_(text, string_type))
                    self._last_sequence = self.get_sequence_number()
                    return ok
                except Exception:
                    return False
            try:
                res = subprocess.run(
                    ["pbcopy"],
                    input=text.encode("utf-8"),
                    timeout=1.5,
                    check=False,
                )
                self._last_sequence = self.get_sequence_number()
                return res.returncode == 0
            except Exception:
                return False

    def write_image_bytes(self, image_bytes: bytes) -> bool:
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                self.mark_suppressed(sha256_pil_image(img))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                png_bytes = buf.getvalue()
        except Exception:
            return False

        self.mark_suppressed(sha256_bytes(image_bytes))
        with self._lock:
            if AppKit is not None and Foundation is not None:
                try:
                    pb = AppKit.NSPasteboard.generalPasteboard()
                    pb.clearContents()
                    png_type = getattr(AppKit, "NSPasteboardTypePNG", "public.png")
                    ns_data = Foundation.NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
                    ok = bool(pb.setData_forType_(ns_data, png_type))
                    self._last_sequence = self.get_sequence_number()
                    return ok
                except Exception:
                    return False
            return False

    def write_file_drop(self, file_path: Path) -> bool:
        if not file_path.exists():
            return False
        digest = sha256_file(file_path)
        self.mark_suppressed(digest)
        abs_path = os.path.abspath(str(file_path))

        with self._lock:
            if AppKit is not None and Foundation is not None:
                try:
                    pb = AppKit.NSPasteboard.generalPasteboard()
                    pb.clearContents()
                    url = Foundation.NSURL.fileURLWithPath_(abs_path)
                    ok = bool(pb.writeObjects_([url]))
                    self._last_sequence = self.get_sequence_number()
                    return ok
                except Exception:
                    return False

            try:
                escaped = abs_path.replace("\\", "\\\\").replace('"', '\\"')
                res = subprocess.run(
                    ["osascript", "-e", f'set the clipboard to POSIX file "{escaped}"'],
                    timeout=2.0,
                    check=False,
                )
                self._last_sequence = self.get_sequence_number()
                return res.returncode == 0
            except Exception:
                return False
