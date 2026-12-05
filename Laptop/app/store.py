from __future__ import annotations

import mimetypes
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Callable, Optional

from .config import AppConfig
from .models import ClipboardItem
from .clipboard_base import ClipboardBackend, sha256_bytes, sha256_file, sha256_text

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(name: str, fallback: str = "file.bin") -> str:
    base = Path(name).name.strip()
    if not base:
        return fallback
    cleaned = _SAFE_FILENAME_RE.sub("_", base)
    return cleaned[:120] or fallback


class ClipboardStore:
    """Thread-safe clipboard item store, file storage, and sync coordinator."""

    def __init__(self, config: AppConfig, clipboard: ClipboardBackend) -> None:
        self.config = config
        self.clipboard = clipboard
        self._lock = threading.RLock()
        self._items: list[ClipboardItem] = []
        self._paused: bool = not config.auto_sync_clipboard
        self._listeners: list[Callable[[str, dict], None]] = []

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused
            self.config.auto_sync_clipboard = not paused
            self.config.save()
        self._notify("status", {"paused": paused})

    def subscribe(self, callback: Callable[[str, dict], None]) -> None:
        with self._lock:
            self._listeners.append(callback)

    def unsubscribe(self, callback: Callable[[str, dict], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _notify(self, event: str, payload: dict) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event, payload)
            except Exception:
                pass

    def list_items(self) -> list[ClipboardItem]:
        with self._lock:
            return list(self._items)

    def get_item(self, item_id: str) -> Optional[ClipboardItem]:
        with self._lock:
            for item in self._items:
                if item.id == item_id:
                    return item
            return None

    def _append_item(self, item: ClipboardItem) -> ClipboardItem:
        with self._lock:
            # Deduplicate if identical to any of the most recent items
            for existing in self._items[:5]:
                if existing.sha256 == item.sha256 and existing.type == item.type:
                    self._cleanup_internal_file(item)
                    return existing

            self._items.insert(0, item)
            while len(self._items) > self.config.history_limit:
                removed = self._items.pop()
                self._cleanup_internal_file(removed)

        self._notify("new_item", {"item": item.to_public_dict()})
        return item

    def _cleanup_internal_file(self, item: ClipboardItem) -> None:
        # Only delete files we created inside ClipSync's cache subfolder, not user's original Explorer files
        if not item.file_path:
            return
        cache_dir = self.config.storage_dir / ".cache"
        try:
            p = Path(item.file_path).resolve()
            if cache_dir.resolve() in p.parents and p.exists():
                p.unlink(missing_ok=True)
        except OSError:
            pass

    def add_text(
        self,
        text: str,
        source_device: str,
        write_to_pc_clipboard: bool = True,
    ) -> ClipboardItem:
        digest = sha256_text(text)
        if write_to_pc_clipboard:
            self.clipboard.write_text(text)

        item = ClipboardItem(
            type="text",
            content=text,
            mime_type="text/plain",
            size=len(text.encode("utf-8")),
            sha256=digest,
            source_device=source_device,
        )
        return self._append_item(item)

    def add_bytes_file(
        self,
        data: bytes,
        filename: str,
        mime_type: Optional[str],
        source_device: str,
        write_to_pc_clipboard: bool = True,
        internal_cache: bool = False,
        precomputed_sha256: Optional[str] = None,
    ) -> ClipboardItem:
        safe_name = sanitize_filename(filename, "upload.bin")
        guessed_mime = mime_type or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        is_image = guessed_mime.startswith("image/")
        item_type = "image" if is_image else "file"

        digest = precomputed_sha256 or sha256_bytes(data)

        # Avoid creating duplicate files on disk if already present in recent items
        with self._lock:
            for existing in self._items[:5]:
                if existing.sha256 == digest and existing.type == item_type:
                    return existing

        item_id = uuid.uuid4().hex
        target_dir = (self.config.storage_dir / ".cache") if internal_cache else self.config.storage_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / f"{item_id[:8]}_{safe_name}"
        dest.write_bytes(data)

        if write_to_pc_clipboard:
            if is_image:
                ok = self.clipboard.write_image_bytes(data)
                if not ok:
                    self.clipboard.write_file_drop(dest)
            else:
                self.clipboard.write_file_drop(dest)

        item = ClipboardItem(
            id=item_id,
            type=item_type,
            content=safe_name,
            mime_type=guessed_mime,
            size=len(data),
            sha256=digest,
            source_device=source_device,
            file_path=str(dest),
        )
        return self._append_item(item)

    def add_local_file(
        self,
        src_path: Path,
        source_device: str,
        write_to_pc_clipboard: bool = False,
    ) -> Optional[ClipboardItem]:
        if not src_path.is_file():
            return None
        mime = mimetypes.guess_type(src_path.name)[0] or "application/octet-stream"
        is_image = mime.startswith("image/")
        digest = sha256_file(src_path)

        # Copy into cache so mobile can still fetch it even if source moves
        cache_dir = self.config.storage_dir / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        item_id = uuid.uuid4().hex
        dest = cache_dir / f"{item_id[:8]}_{sanitize_filename(src_path.name)}"
        shutil.copy2(src_path, dest)

        if write_to_pc_clipboard:
            if is_image:
                self.clipboard.write_image_bytes(dest.read_bytes())
            else:
                self.clipboard.write_file_drop(dest)

        item = ClipboardItem(
            id=item_id,
            type="image" if is_image else "file",
            content=src_path.name,
            mime_type=mime,
            size=dest.stat().st_size,
            sha256=digest,
            source_device=source_device,
            file_path=str(dest),
        )
        return self._append_item(item)

    def copy_item_to_pc_clipboard(self, item_id: str) -> bool:
        item = self.get_item(item_id)
        if not item:
            return False
        if item.type == "text":
            return self.clipboard.write_text(item.content)
        if item.file_path:
            p = Path(item.file_path)
            if p.exists():
                if item.type == "image":
                    if self.clipboard.write_image_bytes(p.read_bytes()):
                        return True
                return self.clipboard.write_file_drop(p)
        return False

    def save_item_to_downloads(
        self,
        item_id: str,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[Path]:
        """Copy an item's file to the download folder with chunked progress callbacks."""
        item = self.get_item(item_id)
        if not item or not item.file_path:
            return None
        src = Path(item.file_path)
        if not src.exists():
            return None

        dest_dir = Path(self.config.download_destination) if self.config.download_destination else self.config.storage_dir
        safe_name = sanitize_filename(item.content, "download.bin")
        dest = dest_dir / safe_name
        total = src.stat().st_size
        if dest.resolve() == src.resolve():
            if progress_cb:
                progress_cb(total, total)
            return dest

        stem, suffix = dest.stem, dest.suffix
        counter = 1
        while True:
            try:
                output = dest.open("xb")
                break
            except FileExistsError:
                dest = dest_dir / f"{stem} ({counter}){suffix}"
                counter += 1

        copied = 0
        try:
            with output, src.open("rb") as f_in:
                while chunk := f_in.read(64 * 1024):
                    output.write(chunk)
                    copied += len(chunk)
                    if progress_cb:
                        progress_cb(copied, total)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        if total == 0 and progress_cb:
            progress_cb(0, 0)
        return dest

    def delete_item(self, item_id: str) -> bool:
        with self._lock:
            for idx, item in enumerate(self._items):
                if item.id == item_id:
                    removed = self._items.pop(idx)
                    self._cleanup_internal_file(removed)
                    self._notify("delete_item", {"id": item_id})
                    return True
        return False

    def clear_history(self) -> None:
        with self._lock:
            for item in self._items:
                self._cleanup_internal_file(item)
            self._items.clear()
        self._notify("clear_history", {})
