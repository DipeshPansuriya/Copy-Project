"""Runtime configuration. Everything is configurable via environment variables."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class AdminConfigError(RuntimeError):
    """Raised at start-up when the admin API is enabled with unsafe credentials."""


_MIN_ADMIN_PASSWORD_LEN = 12
_WEAK_ADMIN_PASSWORDS = {
    "admin",
    "administrator",
    "password",
    "passw0rd",
    "changeme",
    "secret",
    "letmein",
    "root",
    "12345678",
    "123456789012",
    "qwertyuiop12",
}


def validate_admin_config(enabled: bool, username: str, password: str) -> None:
    """Refuse an enabled admin API with a missing, weak or placeholder password.

    Called once at start-up. Never echoes the password value in the error.
    """
    if not enabled:
        return
    if not (username or "").strip():
        raise AdminConfigError("CLIP_ADMIN_ENABLED is true but CLIP_ADMIN_USERNAME is empty")
    pw = password or ""
    low = pw.lower()
    problem = None
    if not pw:
        problem = "is not set"
    elif len(pw) < _MIN_ADMIN_PASSWORD_LEN:
        problem = f"is shorter than {_MIN_ADMIN_PASSWORD_LEN} characters"
    elif low in _WEAK_ADMIN_PASSWORDS or "changethis" in low or "changeme" in low:
        problem = "is a common or placeholder value"
    elif len(set(pw)) < 5:
        problem = "has too little variety"
    elif username.strip().lower() in low:
        problem = "contains the username"
    if problem:
        raise AdminConfigError(
            f"CLIP_ADMIN_ENABLED is true but CLIP_ADMIN_PASSWORD {problem}. "
            "Set a strong, unique password or disable the admin API."
        )


class Settings:
    """App settings, resolved once at import time."""

    app_name: str = "OpenClipboard"

    # Where the SQLite metadata DB and (for the local backend) blobs live.
    data_dir: Path = Path(os.getenv("CLIP_DATA_DIR", str(BASE_DIR / "data")))

    # Storage backend: "minio" (open-source S3 object storage) or "local" disk.
    storage_backend: str = os.getenv("CLIP_STORAGE", "local").lower()

    # MinIO / S3-compatible object storage.
    minio_endpoint: str = os.getenv("MINIO_ENDPOINT", "localhost:9000")
    minio_access_key: str = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
    minio_secret_key: str = os.getenv("MINIO_SECRET_KEY", "minioadmin")
    minio_bucket: str = os.getenv("MINIO_BUCKET", "clipboard")
    minio_secure: bool = _env_bool("MINIO_SECURE", False)

    # Upload limits.
    max_upload_bytes: int = int(os.getenv("CLIP_MAX_UPLOAD_MB", "50")) * 1024 * 1024

    # Total storage quota across all live items (MB). New uploads past it get 507.
    # 0 = unlimited (not recommended on a small VPS disk).
    max_total_bytes: int = int(os.getenv("CLIP_MAX_TOTAL_STORAGE_MB", "2048")) * 1024 * 1024

    # Retention: content is hard-deleted after the chosen TTL.
    min_ttl: int = int(os.getenv("CLIP_MIN_TTL", "30"))
    default_ttl: int = int(os.getenv("CLIP_DEFAULT_TTL", "900"))
    max_ttl: int = int(os.getenv("CLIP_MAX_TTL", str(24 * 3600)))

    # How often the purge worker sweeps expired content (seconds).
    purge_interval: float = float(os.getenv("CLIP_PURGE_INTERVAL", "30"))

    # --- Security settings -------------------------------------------------

    # Allowed hosts (Host header validation). Comma-separated. Default allows
    # localhost/127.0.0.1 for development; set your domain(s) in production.
    allowed_hosts: str = os.getenv("CLIP_ALLOWED_HOSTS", "localhost,127.0.0.1,0.0.0.0")

    # Allowed CORS origins. Comma-separated. Default "*" (dev); restrict in prod.
    cors_origins: str = os.getenv("CLIP_CORS_ORIGINS", "*")

    # Public base URL encoded in the QR code; set your domain in production.
    frontend_host: str = os.getenv("CLIP_FRONTEND_HOST", "http://localhost:8000").rstrip("/")

    # Reverse proxies whose X-Forwarded-For is trusted (comma-separated IPs/CIDRs,
    # e.g. the nginx host or Docker bridge gateway). Empty = never trust it.
    # Wildcards ("*", /0) are rejected at start-up. See app/clientip.py.
    trusted_proxies: str = os.getenv("CLIP_TRUSTED_PROXIES", "")

    # Rate limits (slowapi format, e.g. "10/minute").
    rate_limit_send: str = os.getenv("CLIP_RATE_LIMIT_SEND", "20/minute")
    rate_limit_retrieve: str = os.getenv("CLIP_RATE_LIMIT_RETRIEVE", "30/minute")
    rate_limit_file: str = os.getenv("CLIP_RATE_LIMIT_FILE", "30/minute")
    rate_limit_delete: str = os.getenv("CLIP_RATE_LIMIT_DELETE", "10/minute")

    # Lockout settings for brute-force protection
    max_failed_attempts: int = int(os.getenv("CLIP_MAX_FAILED_ATTEMPTS", "5"))
    lockout_seconds: int = int(os.getenv("CLIP_LOCKOUT_SECONDS", "300"))  # 5 minutes

    # Failed-lookup backoff (guessing the 6-digit code), per client IP. After
    # `max_misses` unknown codes in `window` seconds the client is blocked for
    # `block` seconds, doubling per strike up to `max_block`. See lookup_guard.py.
    lookup_max_misses: int = int(os.getenv("CLIP_LOOKUP_MAX_MISSES", "10"))
    lookup_window_seconds: int = int(os.getenv("CLIP_LOOKUP_WINDOW", "300"))
    lookup_block_seconds: int = int(os.getenv("CLIP_LOOKUP_BLOCK_SECONDS", "60"))
    lookup_max_block_seconds: int = int(os.getenv("CLIP_LOOKUP_MAX_BLOCK_SECONDS", "3600"))

    # Password protection
    password_protection_enabled: bool = _env_bool("CLIP_PASSWORD_PROTECTION", True)

    # --- Admin / monitoring settings ----------------------------------------

    # Off by default. When enabled, start-up fails unless CLIP_ADMIN_PASSWORD is
    # strong (see validate_admin_config). There is no default password.
    admin_enabled: bool = _env_bool("CLIP_ADMIN_ENABLED", False)
    admin_username: str = os.getenv("CLIP_ADMIN_USERNAME", "admin")
    admin_password: str = os.getenv("CLIP_ADMIN_PASSWORD", "")

    # --- Code / upload settings -----------------------------------------------

    code_length: int = 6
    code_chars: str = "0123456789"
    max_code_retries: int = 25

    # --- Cache settings -------------------------------------------------------

    cache_stats_ttl: int = 30

    # --- Upload settings ------------------------------------------------------

    chunk_size: int = 64 * 1024
    magic_bytes_len: int = 4096

    # --- Admin settings -------------------------------------------------------

    admin_session_ttl: int = 3600
    max_admin_sessions: int = 100
    admin_rate_limit: str = os.getenv("CLIP_ADMIN_RATE_LIMIT", "5/minute")

    # --- Database settings --------------------------------------------------

    # Database backend: "sqlite" (default, single-instance) or "postgres" (multi-instance)
    db_backend: str = os.getenv("CLIP_DB_BACKEND", "sqlite")

    # PostgreSQL connection (used when db_backend=postgres)
    pg_host: str = os.getenv("PG_HOST", "localhost")
    pg_port: int = int(os.getenv("PG_PORT", "5432"))
    pg_user: str = os.getenv("PG_USER", "openclipboard")
    pg_password: str = os.getenv("PG_PASSWORD", "openclipboard")
    pg_database: str = os.getenv("PG_DATABASE", "openclipboard")

    @property
    def pg_dsn(self) -> str:
        return f"postgresql://{self.pg_user}:{self.pg_password}@{self.pg_host}:{self.pg_port}/{self.pg_database}"


settings = Settings()
