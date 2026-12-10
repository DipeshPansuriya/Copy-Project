"""Application singletons, wired together in main.py."""

from __future__ import annotations

import asyncio

from slowapi import Limiter

from .clientip import client_ip
from .config import settings
from .storage import Storage

db: DatabaseProtocol | None = None
storage: Storage | None = None

# Rate limiter keyed by the real client IP (X-Forwarded-For only from trusted
# proxies, see clientip.py). Limits applied per-route in api/items.py.
limiter = Limiter(key_func=client_ip)


# Database protocol — both sqlite.db.Database and db_postgres.Database implement this
class DatabaseProtocol:
    async def connect(self) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def execute(self, sql: str, params: tuple = ()) -> None:
        raise NotImplementedError

    async def query(self, sql: str, params: tuple = ()) -> list[dict]:
        raise NotImplementedError

    async def create_item(
        self,
        *,
        code: str,
        kind: str,
        filename: str | None,
        content_type: str,
        size: int,
        object_key: str,
        ttl: int,
        one_shot: bool,
        password_hash: str | None = None,
    ) -> None:
        raise NotImplementedError

    async def get_item(self, code: str) -> dict | None:
        raise NotImplementedError

    async def increment_download(self, code: str) -> None:
        raise NotImplementedError

    async def mark_retrieved(self, code: str) -> None:
        raise NotImplementedError

    async def delete_item(self, code: str) -> None:
        raise NotImplementedError

    async def expired_items(self, now: float | None = None) -> list[dict]:
        raise NotImplementedError

    async def stats(self) -> dict:
        raise NotImplementedError

    async def increment_failed_attempt(self, code: str) -> int:
        raise NotImplementedError

    async def reset_failed_attempts(self, code: str) -> None:
        raise NotImplementedError

    async def is_locked(self, code: str) -> tuple[bool, float | None]:
        raise NotImplementedError

    async def audit_log(
        self,
        action: str,
        code: str | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        raise NotImplementedError

    async def list_audit(self, limit: int = 100) -> list[dict]:
        raise NotImplementedError

    async def list_entries(self, limit: int = 50) -> list[dict]:
        raise NotImplementedError


# Seconds to wait for the storage backend before reporting it down.
STORAGE_PROBE_TIMEOUT = 5.0


async def storage_ok() -> bool:
    """Real storage probe: a stat of a missing key must succeed (None) on a healthy backend."""
    if storage is None:
        return False
    try:
        await asyncio.wait_for(storage.stat("__health_probe__"), timeout=STORAGE_PROBE_TIMEOUT)
        return True
    except Exception:  # noqa: BLE001 - any failure or timeout means "down"
        return False


def get_db() -> DatabaseProtocol:
    if db is None:
        raise RuntimeError("app not started")
    return db


def get_storage() -> Storage:
    if storage is None:
        raise RuntimeError("app not started")
    return storage


def create_database() -> DatabaseProtocol:
    """Factory: create the right database backend based on settings."""
    if settings.db_backend == "postgres":
        from .db_postgres import Database as PostgresDatabase

        return PostgresDatabase()
    else:
        from .db import Database as SqliteDatabase

        return SqliteDatabase(str(settings.data_dir / "clipboard.db"))
