from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional, Protocol

from PIL import Image


@dataclass
class ClipboardSnapshot:
    kind: Literal["text", "image", "file"]
    sha256: str
    text: Optional[str] = None
    image_bytes: Optional[bytes] = None
    file_path: Optional[Path] = None


class ClipboardBackend(Protocol):
    def get_sequence_number(self) -> int: ...

    def mark_suppressed(self, digest: str) -> None: ...

    def consume_if_suppressed(self, digest: str) -> bool: ...

    def read_snapshot(self) -> Optional[ClipboardSnapshot]: ...

    def write_text(self, text: str) -> bool: ...

    def write_image_bytes(self, image_bytes: bytes) -> bool: ...

    def write_file_drop(self, file_path: Path) -> bool: ...


class SuppressionMixin:
    """Thread-safe echo-loop suppression shared across OS clipboard backends."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._suppressed_hashes: dict[str, float] = {}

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
