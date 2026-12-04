from __future__ import annotations

import io
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

import app.clipboard_factory as clipboard_factory
import app.config as cfg_mod
import app.mac_clipboard as mac_clip_mod


def test_create_clipboard_dispatches_by_platform(monkeypatch):
    monkeypatch.setattr(clipboard_factory.sys, "platform", "darwin")
    clip = clipboard_factory.create_clipboard()
    assert isinstance(clip, mac_clip_mod.MacClipboard)


def test_mac_config_paths_and_launch_agent(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CLIPSYNC_DATA_DIR", raising=False)
    monkeypatch.setattr(cfg_mod.sys, "platform", "darwin")
    monkeypatch.setattr(cfg_mod.Path, "home", classmethod(lambda cls: tmp_path))

    data_dir = cfg_mod.get_app_data_dir()
    assert data_dir == tmp_path / "Library" / "Application Support" / cfg_mod.APP_NAME
    assert data_dir.exists()

    assert cfg_mod.is_startup_enabled() is False
    assert cfg_mod.set_startup_enabled(True) is True
    assert cfg_mod.is_startup_enabled() is True

    plist_path = tmp_path / "Library" / "LaunchAgents" / f"{cfg_mod.MAC_LAUNCH_AGENT_ID}.plist"
    with plist_path.open("rb") as f:
        plist = plistlib.load(f)
    assert plist["Label"] == cfg_mod.MAC_LAUNCH_AGENT_ID
    assert plist["RunAtLoad"] is True
    assert "--minimized" in plist["ProgramArguments"]

    assert cfg_mod.set_startup_enabled(False) is True
    assert cfg_mod.is_startup_enabled() is False


def test_mac_clipboard_pbcopy_pbpaste_fallback(monkeypatch):
    monkeypatch.setattr(mac_clip_mod, "AppKit", None)
    monkeypatch.setattr(mac_clip_mod, "Foundation", None)
    copied: list[bytes] = []

    def fake_run(cmd, input=None, capture_output=False, timeout=None, check=False):
        if cmd == ["pbcopy"]:
            copied.append(input)
            return SimpleNamespace(returncode=0, stdout=b"")
        if cmd == ["pbpaste"]:
            return SimpleNamespace(returncode=0, stdout=copied[-1] if copied else b"")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(mac_clip_mod.subprocess, "run", fake_run)
    clip = mac_clip_mod.MacClipboard()

    assert clip.write_text("Hello Mac M1") is True
    snap = clip.read_snapshot()
    assert snap is not None
    assert snap.kind == "text"
    assert snap.text == "Hello Mac M1"
    # Echo suppression should consume the digest written locally
    assert clip.consume_if_suppressed(snap.sha256) is True


def test_mac_clipboard_nspasteboard_image_and_file(tmp_path: Path, monkeypatch):
    sample_file = tmp_path / "sample.txt"
    sample_file.write_text("sync me", encoding="utf-8")

    img = Image.new("RGB", (16, 16), color=(15, 23, 42))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    png_bytes = img_buf.getvalue()

    class FakePB:
        def __init__(self):
            self.changes = 1
            self.items = {}
            self.file_urls = []

        def changeCount(self):
            return self.changes

        def types(self):
            keys = list(self.items.keys())
            if self.file_urls:
                keys.append("public.file-url")
            return keys

        def clearContents(self):
            self.items.clear()
            self.file_urls.clear()
            self.changes += 1

        def setString_forType_(self, text, ptype):
            self.items[ptype] = text
            self.changes += 1
            return True

        def stringForType_(self, ptype):
            return self.items.get(ptype)

        def setData_forType_(self, data, ptype):
            self.items[ptype] = data
            self.changes += 1
            return True

        def dataForType_(self, ptype):
            return self.items.get(ptype)

        def writeObjects_(self, objs):
            self.file_urls = list(objs)
            self.changes += 1
            return True

        def readObjectsForClasses_options_(self, classes, options):
            return list(self.file_urls)

        def propertyListForType_(self, ptype):
            return None

    fake_pb = FakePB()

    class FakeURL:
        def __init__(self, path):
            self._path = path

        @classmethod
        def fileURLWithPath_(cls, path):
            return cls(path)

        def isFileURL(self):
            return True

        def path(self):
            return self._path

    fake_appkit = SimpleNamespace(
        NSPasteboard=SimpleNamespace(generalPasteboard=lambda: fake_pb),
        NSPasteboardTypeFileURL="public.file-url",
        NSPasteboardTypePNG="public.png",
        NSPasteboardTypeTIFF="public.tiff",
        NSPasteboardTypeString="public.utf8-plain-text",
        NSPasteboardURLReadingFileURLsOnlyKey="onlyFiles",
    )
    fake_foundation = SimpleNamespace(
        NSURL=FakeURL,
        NSData=SimpleNamespace(dataWithBytes_length_=lambda b, _n: b),
    )

    monkeypatch.setattr(mac_clip_mod, "AppKit", fake_appkit)
    monkeypatch.setattr(mac_clip_mod, "Foundation", fake_foundation)

    clip = mac_clip_mod.MacClipboard()
    assert clip.write_image_bytes(png_bytes) is True
    img_snap = clip.read_snapshot()
    assert img_snap is not None
    assert img_snap.kind == "image"
    assert clip.consume_if_suppressed(img_snap.sha256) is True

    assert clip.write_file_drop(sample_file) is True
    file_snap = clip.read_snapshot()
    assert file_snap is not None
    assert file_snap.kind == "file"
    assert file_snap.file_path == sample_file
    assert clip.consume_if_suppressed(file_snap.sha256) is True
