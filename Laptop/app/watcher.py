from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Optional

from .clipboard_base import ClipboardBackend
from .store import ClipboardStore


class ClipboardWatcher:
    """Polls OS clipboard sequence/change numbers at low overhead and pushes new items."""

    def __init__(
        self,
        clipboard: ClipboardBackend,
        store: ClipboardStore,
        device_name: str,
        poll_interval: float = 0.25,
    ) -> None:
        self.clipboard = clipboard
        self.store = store
        self.device_name = device_name
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_seq: int = self.clipboard.get_sequence_number()
        self._last_hash: Optional[str] = None
        self._recent_hashes: dict[str, float] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="ClipboardWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=1.5)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                seq = self.clipboard.get_sequence_number()
                if seq != self._last_seq:
                    # Debounce multi-stage clipboard updates (e.g. Windows Snipping Tool)
                    settled_seq = seq
                    for _ in range(4):
                        self._stop_event.wait(0.15)
                        if self._stop_event.is_set():
                            return
                        latest_seq = self.clipboard.get_sequence_number()
                        if latest_seq == settled_seq:
                            break
                        settled_seq = latest_seq

                    self._last_seq = settled_seq
                    if not self.store.paused:
                        self._process_change()
            except Exception:
                pass
            self._stop_event.wait(self.poll_interval)

    def _is_duplicate_recent(self, digest: str) -> bool:
        now = time.monotonic()
        self._recent_hashes = {k: exp for k, exp in self._recent_hashes.items() if exp > now}
        if digest == self._last_hash or digest in self._recent_hashes:
            return True
        self._last_hash = digest
        self._recent_hashes[digest] = now + 8.0
        return False

    def _process_change(self) -> None:
        snap = self.clipboard.read_snapshot()
        if not snap:
            return
        if self.clipboard.consume_if_suppressed(snap.sha256):
            self._last_hash = snap.sha256
            return
        if self._is_duplicate_recent(snap.sha256):
            return

        if snap.kind == "text" and snap.text:
            self.store.add_text(
                text=snap.text,
                source_device=self.device_name,
                write_to_pc_clipboard=False,
            )
        elif snap.kind == "image" and snap.image_bytes:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.store.add_bytes_file(
                data=snap.image_bytes,
                filename=f"screenshot_{ts}.png",
                mime_type="image/png",
                source_device=self.device_name,
                write_to_pc_clipboard=False,
                internal_cache=True,
                precomputed_sha256=snap.sha256,
            )
        elif snap.kind == "file" and snap.file_path:
            self.store.add_local_file(
                src_path=snap.file_path,
                source_device=self.device_name,
                write_to_pc_clipboard=False,
            )
