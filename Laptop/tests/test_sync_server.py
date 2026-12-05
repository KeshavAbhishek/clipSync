from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from PIL import Image
from fastapi.testclient import TestClient

from app.config import AppConfig
from app.server import ConnectionManager, create_fastapi_app
from app.store import ClipboardStore
from app.clipboard_base import sha256_pil_image


class DummyClipboard:
    """In-memory clipboard stub so tests don't clobber the user's real clipboard."""

    def __init__(self) -> None:
        self.last_text: str | None = None
        self.last_image: bytes | None = None
        self.last_file: Path | None = None

    def write_text(self, text: str) -> bool:
        self.last_text = text
        return True

    def write_image_bytes(self, image_bytes: bytes) -> bool:
        self.last_image = image_bytes
        return True

    def write_file_drop(self, file_path: Path) -> bool:
        self.last_file = file_path
        return True


def make_test_client(
    tmp_path: Path, manager: ConnectionManager | None = None
) -> tuple[TestClient, AppConfig, ClipboardStore, DummyClipboard]:
    cfg = AppConfig(
        port=8799,
        pin="123456",
        token="test-secret-token",
        device_name="TestLaptop",
        downloads_dir=str(tmp_path / "downloads"),
    )
    clip = DummyClipboard()
    store = ClipboardStore(config=cfg, clipboard=clip)  # type: ignore[arg-type]
    manager = manager or ConnectionManager()
    app = create_fastapi_app(config=cfg, store=store, manager=manager)
    return TestClient(app), cfg, store, clip


def test_health_and_pairing(tmp_path: Path):
    client, cfg, _, _ = make_test_client(tmp_path)
    with client:
        res = client.get("/api/health")
        assert res.status_code == 200
        assert res.json()["ok"] is True
        assert res.json()["device_name"] == "TestLaptop"

        bad = client.post("/api/pair", json={"pin": "000000", "device_name": "Phone"})
        assert bad.status_code == 403

        good = client.post("/api/pair", json={"pin": cfg.pin, "device_name": "Phone"})
        assert good.status_code == 200
        assert good.json()["token"] == cfg.token


def test_nearby_pair_requires_pc_approval_and_is_single_use(tmp_path: Path):
    manager = ConnectionManager()
    client, cfg, _, _ = make_test_client(tmp_path, manager)
    with client:
        assert client.post("/api/nearby-pair", headers={"Origin": "https://example.com"}).status_code == 403
        start = client.post("/api/nearby-pair")
        assert start.status_code == 200
        assert "token" not in start.json()
        key = start.json()["key"]
        headers = {"Authorization": f"Bearer {key}"}
        assert client.post("/api/nearby-pair").status_code == 409
        assert client.post("/api/nearby-pair/claim", headers=headers).status_code == 202

        pending = manager.nearby_pairing.pending()
        assert pending and pending.code == start.json()["code"]
        manager.nearby_pairing.decide(pending, True)
        assert manager.nearby_pairing.claim(key, "different-device") is None

        claim = client.post("/api/nearby-pair/claim", headers=headers)
        assert claim.status_code == 200
        assert claim.json()["token"] == cfg.token
        assert client.post("/api/nearby-pair/claim", headers=headers).status_code == 404

        second = client.post("/api/nearby-pair").json()
        pending = manager.nearby_pairing.pending()
        assert pending
        manager.nearby_pairing.decide(pending, False)
        headers = {"Authorization": f"Bearer {second['key']}"}
        assert client.post("/api/nearby-pair/claim", headers=headers).status_code == 404


def test_text_push_and_auth(tmp_path: Path):
    client, cfg, store, clip = make_test_client(tmp_path)
    with client:
        unauth = client.get("/api/items")
        assert unauth.status_code == 401

        headers = {"Authorization": f"Bearer {cfg.token}"}
        push = client.post(
            "/api/text",
            headers=headers,
            json={"text": "Hello from phone!", "source_device": "Android"},
        )
        assert push.status_code == 200
        item = push.json()["item"]
        assert item["type"] == "text"
        assert item["content"] == "Hello from phone!"
        assert clip.last_text == "Hello from phone!"

        listed = client.get("/api/items", headers=headers).json()["items"]
        assert len(listed) == 1
        assert listed[0]["content"] == "Hello from phone!"

        # Duplicate consecutive item should deduplicate
        store.add_text("Hello from phone!", source_device="Android", write_to_pc_clipboard=False)
        assert len(store.list_items()) == 1


def test_image_upload_download_and_delete(tmp_path: Path):
    client, cfg, _, clip = make_test_client(tmp_path)
    headers = {"Authorization": f"Bearer {cfg.token}"}

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(37, 99, 235)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    with client:
        up = client.post(
            "/api/upload",
            headers=headers,
            data={"source_device": "iPhone"},
            files={"file": ("shot.png", png_bytes, "image/png")},
        )
        assert up.status_code == 200
        item = up.json()["item"]
        assert item["type"] == "image"
        assert clip.last_image == png_bytes

        dl = client.get(f"{item['file_url']}?token={cfg.token}")
        assert dl.status_code == 200
        assert dl.content == png_bytes

        rm = client.delete(f"/api/items/{item['id']}", headers=headers)
        assert rm.status_code == 200
        assert client.get("/api/items", headers=headers).json()["items"] == []


def test_websocket_realtime_sync(tmp_path: Path):
    client, cfg, store, _ = make_test_client(tmp_path)
    with client:
        with client.websocket_connect(f"/ws?token={cfg.token}&device=Pixel") as ws:
            init_msg = ws.receive_json()
            assert init_msg["event"] == "init"
            assert init_msg["items"] == []

            # Simulate PC copying text
            store.add_text("Copied on Windows", source_device="TestLaptop", write_to_pc_clipboard=False)
            new_msg = ws.receive_json()
            assert new_msg["event"] == "new_item"
            assert new_msg["item"]["content"] == "Copied on Windows"

            # Simulate Phone pushing text over WebSocket
            ws.send_json({"action": "push_text", "text": "Sent via WS", "source_device": "Pixel"})
            ws_reply = ws.receive_json()
            assert ws_reply["event"] == "new_item"
            assert ws_reply["item"]["content"] == "Sent via WS"


def test_screenshot_pixel_hash_dedup_and_chunked_download(tmp_path: Path):
    _, _, store, _ = make_test_client(tmp_path)

    img_rgb = Image.new("RGB", (24, 24), color=(16, 185, 129))
    img_rgba = img_rgb.convert("RGBA")
    assert sha256_pil_image(img_rgb) == sha256_pil_image(img_rgba)

    buf = io.BytesIO()
    img_rgb.save(buf, format="PNG")
    digest = sha256_pil_image(img_rgb)

    first = store.add_bytes_file(
        data=buf.getvalue(),
        filename="shot1.png",
        mime_type="image/png",
        source_device="TestLaptop",
        write_to_pc_clipboard=False,
        internal_cache=True,
        precomputed_sha256=digest,
    )
    second = store.add_bytes_file(
        data=buf.getvalue(),
        filename="shot2.png",
        mime_type="image/png",
        source_device="TestLaptop",
        write_to_pc_clipboard=False,
        internal_cache=True,
        precomputed_sha256=digest,
    )
    assert first.id == second.id
    assert len(store.list_items()) == 1

    payload = b"A" * (150 * 1024)
    file_item = store.add_bytes_file(
        data=payload,
        filename="report.bin",
        mime_type="application/octet-stream",
        source_device="Android",
        write_to_pc_clipboard=False,
        internal_cache=True,
    )

    progress_events: list[tuple[int, int]] = []
    saved = store.save_item_to_downloads(
        file_item.id, progress_cb=lambda c, t: progress_events.append((c, t))
    )
    assert saved is not None
    assert saved.exists()
    assert saved.read_bytes() == payload
    assert len(progress_events) >= 2
    assert progress_events[-1] == (len(payload), len(payload))


def test_downloads_reuse_the_selected_folder_without_overwriting(tmp_path: Path):
    _, cfg, store, _ = make_test_client(tmp_path)
    folder = tmp_path / "My download folder"
    folder.mkdir()
    cfg.download_destination = str(folder)
    config_path = tmp_path / "config.json"
    cfg.save(config_path)
    assert AppConfig.load(config_path).download_destination == str(folder)

    item = store.add_bytes_file(b"new", "report.txt", None, "Android", write_to_pc_clipboard=False)
    original = folder / "report.txt"
    original.write_bytes(b"original")
    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(store.save_item_to_downloads, [item.id, item.id]))
    assert set(saved) == {folder / "report (1).txt", folder / "report (2).txt"}
    assert all(path.read_bytes() == b"new" for path in saved)
    assert original.read_bytes() == b"original"

    cfg.download_destination = str(tmp_path / "unavailable")
    with pytest.raises(FileNotFoundError):
        store.save_item_to_downloads(item.id)
    assert not (cfg.storage_dir / "report.txt").exists()
