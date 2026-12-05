from __future__ import annotations

import asyncio
import json
import secrets
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

import qrcode
import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from PIL import Image

from .config import AppConfig, MAX_FILE_SIZE_BYTES, get_lan_ip, resource_path
from .models import PairRequest, TextPushRequest
from .nearby_pairing import NearbyPairing
from .store import ClipboardStore


class ConnectionManager:
    """Manages active WebSocket clients and thread-safe async broadcasts."""

    def __init__(self) -> None:
        self.active: dict[str, tuple[WebSocket, str]] = {}
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = threading.Lock()
        self.on_count_change: Optional[Callable[[list[str]], None]] = None
        self.nearby_pairing = NearbyPairing()

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def connected_devices(self) -> list[str]:
        with self._lock:
            return [name for _, name in self.active.values()]

    async def connect(self, client_id: str, ws: WebSocket, device_name: str) -> None:
        await ws.accept()
        with self._lock:
            self.active[client_id] = (ws, device_name)
            devices = [name for _, name in self.active.values()]
        self._emit_count(devices)

    def disconnect(self, client_id: str) -> None:
        with self._lock:
            self.active.pop(client_id, None)
            devices = [name for _, name in self.active.values()]
        self._emit_count(devices)

    def _emit_count(self, devices: list[str]) -> None:
        if self.on_count_change:
            try:
                self.on_count_change(devices)
            except Exception:
                pass

    def broadcast_threadsafe(self, event: str, payload: dict) -> None:
        if not self.loop or self.loop.is_closed():
            return
        message = json.dumps({"event": event, **payload})
        asyncio.run_coroutine_threadsafe(self._broadcast_raw(message), self.loop)

    async def _broadcast_raw(self, message: str) -> None:
        with self._lock:
            clients = list(self.active.items())
        dead: list[str] = []
        for cid, (ws, _) in clients:
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(cid)
        for cid in dead:
            self.disconnect(cid)


def build_pairing_url(config: AppConfig, ip: Optional[str] = None) -> str:
    host = ip or get_lan_ip()
    return f"http://{host}:{config.port}/?token={config.token}"


def generate_qr_image(url: str, box_size: int = 8) -> Image.Image:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    return qr.make_image(fill_color="#111827", back_color="#FFFFFF").convert("RGB")


def create_fastapi_app(
    config: AppConfig,
    store: ClipboardStore,
    manager: ConnectionManager,
) -> FastAPI:
    web_dir = resource_path("web")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        manager.set_loop(asyncio.get_running_loop())
        yield

    app = FastAPI(title="ClipSync LAN Server", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def verify_token(
        authorization: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
    ) -> str:
        candidate = token
        if not candidate and authorization and authorization.lower().startswith("bearer "):
            candidate = authorization[7:].strip()
        if not candidate or not secrets.compare_digest(candidate, config.token):
            raise HTTPException(status_code=401, detail="Invalid or missing pairing token")
        return candidate

    store.subscribe(lambda ev, data: manager.broadcast_threadsafe(ev, data))

    @app.get("/api/health")
    def health():
        return {
            "ok": True,
            "device_name": config.device_name,
            "requires_pin": True,
            "connected_clients": len(manager.connected_devices()),
        }

    @app.post("/api/pair")
    def pair(req: PairRequest):
        if not secrets.compare_digest(req.pin.strip(), config.pin):
            raise HTTPException(status_code=403, detail="Incorrect PIN")
        return {
            "token": config.token,
            "device_name": config.device_name,
            "port": config.port,
        }

    @app.post("/api/nearby-pair")
    def request_nearby_pair(request: Request):
        if request.headers.get("origin"):
            raise HTTPException(status_code=403)
        pending = manager.nearby_pairing.start(request.client.host if request.client else "")
        if not pending:
            raise HTTPException(status_code=409, detail="The PC already has a join request. Try again shortly.")
        return {"key": pending.key, "code": pending.code, "device_name": config.device_name}

    @app.post("/api/nearby-pair/claim")
    def claim_nearby_pair(
        request: Request,
        authorization: str = Header(pattern=r"^Bearer [A-Za-z0-9_-]{32}$"),
    ):
        token = config.token
        approved = manager.nearby_pairing.claim(
            authorization.removeprefix("Bearer "), request.client.host if request.client else ""
        )
        if approved is None:
            raise HTTPException(status_code=404, detail="The join request expired or was declined.")
        if not approved:
            return JSONResponse(status_code=202, content={"pending": True})
        return {"token": token, "device_name": config.device_name}

    @app.get("/api/items")
    def list_items(_token: str = Depends(verify_token)):
        return {
            "items": [item.to_public_dict() for item in store.list_items()],
            "paused": store.paused,
            "device_name": config.device_name,
        }

    @app.post("/api/text")
    def push_text(req: TextPushRequest, _token: str = Depends(verify_token)):
        if not req.text:
            raise HTTPException(status_code=400, detail="Text cannot be empty")
        item = store.add_text(
            text=req.text,
            source_device=req.source_device or "Mobile",
            write_to_pc_clipboard=True,
        )
        return {"item": item.to_public_dict()}

    @app.post("/api/upload")
    async def upload_file(
        file: UploadFile = File(...),
        source_device: str = Form(default="Mobile"),
        _token: str = Depends(verify_token),
    ):
        data = await file.read()
        if not data:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        if len(data) > MAX_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds {MAX_FILE_SIZE_BYTES // (1024 * 1024)} MB limit",
            )
        item = store.add_bytes_file(
            data=data,
            filename=file.filename or "upload.bin",
            mime_type=file.content_type,
            source_device=source_device or "Mobile",
            write_to_pc_clipboard=True,
            internal_cache=True,
        )
        return {"item": item.to_public_dict()}

    @app.get("/api/files/{item_id}")
    def get_file(item_id: str, download: bool = False, _token: str = Depends(verify_token)):
        item = store.get_item(item_id)
        if not item or not item.file_path:
            raise HTTPException(status_code=404, detail="File not found")
        path = Path(item.file_path)
        if not path.exists():
            raise HTTPException(status_code=404, detail="File no longer on disk")
        disposition = "attachment" if download else "inline"
        return FileResponse(
            path=path,
            media_type=item.mime_type,
            filename=item.content if download else None,
            headers={"Content-Disposition": f'{disposition}; filename="{item.content}"'},
        )

    @app.delete("/api/items/{item_id}")
    def delete_item(item_id: str, _token: str = Depends(verify_token)):
        if not store.delete_item(item_id):
            raise HTTPException(status_code=404, detail="Item not found")
        return {"ok": True}

    @app.delete("/api/items")
    def clear_items(_token: str = Depends(verify_token)):
        store.clear_history()
        return {"ok": True}

    @app.websocket("/ws")
    async def websocket_endpoint(
        ws: WebSocket,
        token: Optional[str] = Query(default=None),
        device: str = Query(default="Mobile"),
    ):
        if not token or not secrets.compare_digest(token, config.token):
            await ws.close(code=4401)
            return

        client_id = uuid.uuid4().hex
        device_label = device.strip()[:40] or "Mobile"
        await manager.connect(client_id, ws, device_label)
        try:
            await ws.send_text(
                json.dumps(
                    {
                        "event": "init",
                        "items": [item.to_public_dict() for item in store.list_items()],
                        "paused": store.paused,
                        "device_name": config.device_name,
                    }
                )
            )
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                action = msg.get("action")
                if action == "ping":
                    await ws.send_text(json.dumps({"event": "pong"}))
                elif action == "push_text":
                    text = str(msg.get("text", ""))
                    if text:
                        store.add_text(
                            text=text,
                            source_device=str(msg.get("source_device") or device_label),
                            write_to_pc_clipboard=True,
                        )
        except WebSocketDisconnect:
            pass
        finally:
            manager.disconnect(client_id)

    # Web/PWA Companion routes
    @app.get("/", response_class=HTMLResponse)
    def serve_index():
        index_file = web_dir / "index.html"
        if index_file.exists():
            return HTMLResponse(index_file.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>ClipSync Server Running</h1>")

    @app.get("/manifest.json")
    def serve_manifest():
        p = web_dir / "manifest.json"
        if p.exists():
            return JSONResponse(json.loads(p.read_text(encoding="utf-8")))
        raise HTTPException(status_code=404)

    @app.get("/sw.js")
    def serve_sw():
        p = web_dir / "sw.js"
        if p.exists():
            return FileResponse(p, media_type="application/javascript")
        raise HTTPException(status_code=404)

    @app.get("/icon.png")
    def serve_icon():
        p = web_dir / "icon.png"
        if p.exists():
            return FileResponse(p, media_type="image/png")
        raise HTTPException(status_code=404)

    return app


class SyncServerThread:
    """Runs FastAPI/Uvicorn in a background thread with clean shutdown."""

    def __init__(self, app: FastAPI, host: str = "0.0.0.0", port: int = 8765) -> None:
        self.host = host
        self.port = port
        self._uv_config = uvicorn.Config(
            app=app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            log_config=None,
        )
        self._server = uvicorn.Server(self._uv_config)
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._server.run,
            name="SyncServerThread",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._server.should_exit = True
        if self._thread:
            self._thread.join(timeout=2.5)
