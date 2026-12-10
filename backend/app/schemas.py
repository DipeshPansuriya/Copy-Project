"""Pydantic response models."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from pydantic import BaseModel


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


class SendResponse(BaseModel):
    code: str
    kind: str
    filename: str | None = None
    size: int
    ttl: int
    created_at: str
    expires_at: str
    one_shot: bool
    url: str
    qr_code: str | None = None  # base64-encoded PNG


class ItemInfo(BaseModel):
    code: str
    kind: str
    filename: str | None = None
    content_type: str | None = None
    size: int
    created_at: str
    expires_at: str
    one_shot: bool
    retrieved_at: str | None = None
    downloads: int
    expired: bool


class RetrieveResponse(BaseModel):
    item: ItemInfo
    file_url: str
    text: str | None = None


class StatsResponse(BaseModel):
    active: int
    bytes: int


def info_from_row(row: dict) -> ItemInfo:
    return ItemInfo(
        code=row["code"],
        kind=row["kind"],
        filename=row["filename"],
        content_type=row["content_type"],
        size=int(row["size"]),
        created_at=_iso(row["created_at"]),
        expires_at=_iso(row["expires_at"]),
        one_shot=bool(row["one_shot"]),
        retrieved_at=_iso(row["retrieved_at"]),
        downloads=int(row["downloads"]),
        expired=row["expires_at"] < time.time(),
    )
