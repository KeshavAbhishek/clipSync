from __future__ import annotations

import argparse
import os
import socket
import sys
import traceback
from tkinter import messagebox

from app.clipboard_factory import create_clipboard
from app.config import AppConfig, get_app_data_dir, get_lan_ip, is_startup_enabled, set_startup_enabled
from app.discovery import DiscoveryResponder
from app.gui import ClipSyncGUI
from app.server import ConnectionManager, SyncServerThread, build_pairing_url, create_fastapi_app
from app.store import ClipboardStore
from app.watcher import ClipboardWatcher

ERROR_ALREADY_EXISTS = 183


def acquire_single_instance_mutex(name: str = "Global\\ClipSyncLaptopSyncMutex"):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, name)
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            return None
        return handle

    try:
        import fcntl

        lock_path = get_app_data_dir() / "clipsync.lock"
        fh = lock_path.open("w", encoding="utf-8")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.write(str(os.getpid()))
        fh.flush()
        return fh
    except OSError:
        return None
    except Exception:
        return True


def is_port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def main() -> int:
    parser = argparse.ArgumentParser(description="ClipSync Laptop Clipboard Sync")
    parser.add_argument("--minimized", action="store_true", help="Start hidden in system tray")
    parser.add_argument("--port", type=int, default=None, help="Override listening port")
    args = parser.parse_args()

    mutex = acquire_single_instance_mutex()
    if mutex is None:
        if args.minimized:
            return 0
        location = "menu bar" if sys.platform == "darwin" else "system tray (bottom-right taskbar)"
        messagebox.showinfo(
            "ClipSync Already Running",
            f"ClipSync is already running in the {location}.",
        )
        return 0

    config = AppConfig.load()
    if sys.platform == "win32" and getattr(sys, "frozen", False) and not config.windows_startup_configured:
        if is_startup_enabled() or set_startup_enabled(True):
            config.windows_startup_configured = True
            config.save()
    if args.port:
        config.port = args.port

    if not is_port_available(config.port):
        # Find an open port automatically if default 8765 is busy
        for candidate in range(8766, 8800):
            if is_port_available(candidate):
                config.port = candidate
                config.save()
                break

    clipboard = create_clipboard()
    store = ClipboardStore(config=config, clipboard=clipboard)
    manager = ConnectionManager()
    fastapi_app = create_fastapi_app(config=config, store=store, manager=manager)

    server = SyncServerThread(fastapi_app, host="0.0.0.0", port=config.port)
    watcher = ClipboardWatcher(clipboard=clipboard, store=store, device_name=config.device_name)

    server.start()
    discovery = DiscoveryResponder(config)
    discovery.start()
    watcher.start()

    print(f"ClipSync running at {build_pairing_url(config, get_lan_ip())}")

    def shutdown() -> None:
        discovery.stop()
        watcher.stop()
        server.stop()

    gui = ClipSyncGUI(
        config=config,
        store=store,
        manager=manager,
        on_quit=shutdown,
        start_minimized=args.minimized,
    )
    try:
        gui.run()
    finally:
        shutdown()
    return 0


if __name__ == "__main__":
    # In PyInstaller --windowed mode, sys.stdout/stderr are None; avoid AttributeError in libs
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        try:
            crash_file = get_app_data_dir() / "crash.log"
            crash_file.write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        raise
