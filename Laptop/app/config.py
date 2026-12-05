from __future__ import annotations

import json
import os
import plistlib
import secrets
import socket
import string
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

APP_NAME = "ClipSync"
MAC_LAUNCH_AGENT_ID = "com.clipsync.app"
DEFAULT_PORT = 8765
MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_CLIPBOARD_FILE_SYNC_BYTES = 25 * 1024 * 1024  # 25 MB for Explorer Ctrl+C auto-sync
HISTORY_LIMIT = 50


def resource_path(relative_path: str) -> Path:
    """Resolve resource path both in development and inside PyInstaller bundle."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / relative_path


def get_app_data_dir() -> Path:
    override = os.environ.get("CLIPSYNC_DATA_DIR")
    if override:
        path = Path(override)
        path.mkdir(parents=True, exist_ok=True)
        return path

    if sys.platform == "darwin":
        candidates = [
            Path.home() / "Library" / "Application Support" / APP_NAME,
            Path.cwd() / "ClipSyncData",
        ]
    else:
        appdata = os.environ.get("APPDATA")
        candidates = [
            (Path(appdata) / APP_NAME) if appdata else (Path.home() / ".clipsync" / APP_NAME),
            Path.cwd() / "ClipSyncData",
        ]
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError:
            continue
    return Path.cwd()


def get_default_downloads_dir() -> Path:
    candidates = [
        Path.home() / "Downloads" / APP_NAME,
        get_app_data_dir() / "ReceivedFiles",
    ]
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError:
            continue
    return get_app_data_dir()


def get_lan_ip() -> str:
    """Detect the primary LAN IPv4 address used for local Wi-Fi/Ethernet."""
    candidates: list[str] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                candidates.append(ip)
    except OSError:
        pass

    # Prefer private LAN ranges (192.168.x.x, 10.x.x.x, 172.16-31.x.x)
    for prefix in ("192.168.", "10.", "172."):
        for ip in candidates:
            if ip.startswith(prefix):
                return ip

    return candidates[0] if candidates else "127.0.0.1"


def generate_pin(length: int = 6) -> str:
    return "".join(secrets.choice(string.digits) for _ in range(length))


def generate_token() -> str:
    return secrets.token_urlsafe(24)


@dataclass
class AppConfig:
    port: int = DEFAULT_PORT
    pin: str = ""
    token: str = ""
    device_name: str = ""
    downloads_dir: str = ""
    download_destination: str = ""
    history_limit: int = HISTORY_LIMIT
    auto_sync_clipboard: bool = True
    windows_startup_configured: bool = False

    def __post_init__(self) -> None:
        if not self.pin:
            self.pin = generate_pin()
        if not self.token:
            self.token = generate_token()
        if not self.device_name:
            fallback = "Mac" if sys.platform == "darwin" else "Windows PC"
            self.device_name = socket.gethostname() or fallback
        if not self.downloads_dir:
            self.downloads_dir = str(get_default_downloads_dir())

    @property
    def storage_dir(self) -> Path:
        path = Path(self.downloads_dir)
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError:
            fallback = get_default_downloads_dir()
            self.downloads_dir = str(fallback)
            return fallback

    @classmethod
    def load(cls, config_path: Optional[Path] = None) -> "AppConfig":
        path = config_path or (get_app_data_dir() / "config.json")
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                cfg = cls(
                    port=int(raw.get("port", DEFAULT_PORT)),
                    pin=str(raw.get("pin", "")),
                    token=str(raw.get("token", "")),
                    device_name=str(raw.get("device_name", "")),
                    downloads_dir=str(raw.get("downloads_dir", "")),
                    download_destination=str(raw.get("download_destination", "")),
                    history_limit=int(raw.get("history_limit", HISTORY_LIMIT)),
                    auto_sync_clipboard=bool(raw.get("auto_sync_clipboard", True)),
                    windows_startup_configured=bool(raw.get("windows_startup_configured", False)),
                )
                cfg.save(path)
                return cfg
            except (OSError, ValueError, TypeError):
                pass
        cfg = cls()
        cfg.save(path)
        return cfg

    def save(self, config_path: Optional[Path] = None) -> None:
        path = config_path or (get_app_data_dir() / "config.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    def rotate_credentials(self, config_path: Optional[Path] = None) -> None:
        self.pin = generate_pin()
        self.token = generate_token()
        self.save(config_path)


def _mac_launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_LAUNCH_AGENT_ID}.plist"


def is_startup_enabled() -> bool:
    if sys.platform == "darwin":
        return _mac_launch_agent_path().exists()
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> bool:
    """Register or unregister ClipSync at user login (Windows Registry or macOS LaunchAgent)."""
    if sys.platform == "darwin":
        plist_path = _mac_launch_agent_path()
        try:
            if enabled:
                plist_path.parent.mkdir(parents=True, exist_ok=True)
                if getattr(sys, "frozen", False):
                    args = [sys.executable, "--minimized"]
                else:
                    main_script = str(Path(__file__).resolve().parent.parent / "main.py")
                    args = [sys.executable, main_script, "--minimized"]
                payload = {
                    "Label": MAC_LAUNCH_AGENT_ID,
                    "ProgramArguments": args,
                    "RunAtLoad": True,
                }
                with plist_path.open("wb") as f:
                    plistlib.dump(payload, f)
            else:
                plist_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}" --minimized'
                else:
                    main_script = Path(__file__).resolve().parent.parent / "main.py"
                    cmd = f'"{sys.executable}" "{main_script}" --minimized'
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
