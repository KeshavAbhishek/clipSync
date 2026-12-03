from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional
from pydantic import BaseModel, Field
import uuid


ItemType = Literal["text", "image", "file"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ClipboardItem(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    type: ItemType
    content: str  # Text content for type=='text', or filename/label for image/file
    mime_type: str = "text/plain"
    size: int = 0
    sha256: str = ""
    source_device: str = "Unknown"
    created_at: str = Field(default_factory=utc_now_iso)
    file_path: Optional[str] = Field(default=None, exclude=True)

    def to_public_dict(self) -> dict:
        data = self.model_dump()
        if self.type in ("image", "file"):
            data["file_url"] = f"/api/files/{self.id}"
        else:
            data["file_url"] = None
        return data


class PairRequest(BaseModel):
    pin: str
    device_name: str = "Mobile Device"


class TextPushRequest(BaseModel):
    text: str
    source_device: str = "Mobile Device"
