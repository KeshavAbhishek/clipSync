from __future__ import annotations

import sys

from .clipboard_base import ClipboardBackend


def create_clipboard() -> ClipboardBackend:
    """Instantiate the native clipboard backend for the current OS."""
    if sys.platform == "win32":
        from .win_clipboard import WindowsClipboard

        return WindowsClipboard()
    if sys.platform == "darwin":
        from .mac_clipboard import MacClipboard

        return MacClipboard()
    raise RuntimeError(f"Unsupported platform for native clipboard backend: {sys.platform}")
