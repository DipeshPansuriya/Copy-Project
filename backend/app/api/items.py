"""HTTP API: send / retrieve / download / delete / stats."""

from __future__ import annotations

import base64
import io
import logging
import pathlib
import secrets
import time
import urllib.parse
import uuid

import qrcode
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

from .. import deps
from ..cache import cache
from ..clientip import client_ip
from ..config import settings
from ..filetype import detect_mime
from ..lookup_guard import guard as lookup_guard
from ..schemas import ItemInfo, RetrieveResponse, SendResponse, StatsResponse, _iso, info_from_row

router = APIRouter(prefix="/api")
log = logging.getLogger("openclip.api")

TEXT_KIND = "text"

# Lockout settings for brute-force protection (from config)
MAX_FAILED_ATTEMPTS = settings.max_failed_attempts
LOCKOUT_SECONDS = settings.lockout_seconds

# Allowed real MIME types for images (verified by magic bytes, not client header)
ALLOWED_IMAGE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}

# Magic-byte signatures for executable formats that must be rejected
EXECUTABLE_MAGIC = {
    b"\x7fELF": "ELF executable (Linux/Unix)",
    b"MZ": "PE executable (Windows .exe/.dll)",
    b"\xca\xfe\xba\xbe": "Mach-O universal (macOS)",
    b"\xca\xfe\xba\xbf": "Mach-O 64-bit (macOS)",
    b"\xfe\xed\xfa\xce": "Mach-O 32-bit (macOS)",
    b"\xfe\xed\xfa\xcf": "Mach-O 64-bit (macOS)",
}

# Text/script shebangs that indicate executable scripts
SCRIPT_SHEBANGS = (b"#!",)

# Cache TTLs (seconds)
CACHE_STATS_TTL = settings.cache_stats_ttl


def _gen_code() -> str:
    """Generate a secure random code: 6 digits (10^6 = 1,000,000 combinations)."""
    return "".join(secrets.choice(settings.code_chars) for _ in range(settings.code_length))


def _valid_code(code: str) -> bool:
    """Validate code format: 6 digits (0-9)."""
    return bool(
        code and len(code) == settings.code_length and all(c in settings.code_chars for c in code)
    )


def _is_executable(data: bytes) -> bool:
    """Detect executable files by magic bytes, regardless of extension."""
    if len(data) < 4:
        return False
    for magic_bytes in EXECUTABLE_MAGIC:
        if data.startswith(magic_bytes):
            return True
    return bool(data.startswith(SCRIPT_SHEBANGS))


def _verify_image_mime(data: bytes) -> str:
    """Return the real MIME type of image data using magic bytes.

    Raises HTTPException(422) if it is not a recognized image format.
    """
    mime = detect_mime(data)
    if mime not in ALLOWED_IMAGE_MIMES:
        raise HTTPException(
            status_code=422,
            detail=f"Uploaded file is not a supported image (detected: {mime})",
        )
    return mime


# Bytes of uploads currently being written by this process. Added to the stored
# total so parallel uploads cannot jointly overshoot the quota.
_inflight_bytes = 0


def _quota_error(limit: int) -> HTTPException:
    return HTTPException(
        status_code=507,
        detail=f"Server storage is full ({limit // (1024 * 1024)} MB limit). Try again later.",
    )


async def _stream_upload_with_validation(
    storage,
    file: UploadFile,
    object_key: str,
    max_bytes: int,
    kind: str,
):
    """Stream an uploaded file to storage chunk by chunk, never buffering it.

    Only the first chunk is held back to verify the real file type by magic
    bytes; everything after is written as it is read. Enforces the per-file
    cap (413) and the total storage quota (507) while reading, and removes the
    partial blob on any failure.

    Returns (size, content_type).
    """
    global _inflight_bytes

    quota = settings.max_total_bytes
    used = (await deps.get_db().stats())["bytes"] if quota else 0
    size = 0
    counted = 0
    magic_prefix = bytearray()
    head: list[bytes] = []

    async def _read() -> bytes:
        nonlocal size, counted
        global _inflight_bytes
        chunk = await file.read(settings.chunk_size)
        if not chunk:
            return b""
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds the {max_bytes // (1024 * 1024)} MB limit",
            )
        _inflight_bytes += len(chunk)
        counted += len(chunk)
        if quota and used + _inflight_bytes > quota:
            raise _quota_error(quota)
        return chunk

    try:
        # Read just enough to sniff the type, then validate before storing anything.
        while len(magic_prefix) < settings.magic_bytes_len:
            chunk = await _read()
            if not chunk:
                break
            head.append(chunk)
            magic_prefix.extend(chunk[: settings.magic_bytes_len - len(magic_prefix)])

        if size == 0:
            raise HTTPException(status_code=422, detail="Empty content")

        magic_bytes = bytes(magic_prefix)
        if kind == "image":
            content_type = _verify_image_mime(magic_bytes)
        else:
            if _is_executable(magic_bytes):
                raise HTTPException(status_code=422, detail="Executable file types are not allowed")
            content_type = detect_mime(magic_bytes)

        async def _body():
            for chunk in head:
                yield chunk
            while chunk := await _read():
                yield chunk

        await storage.put_stream(object_key, _body(), content_type)
        return size, content_type
    except BaseException:
        await storage.delete(object_key)  # drop any partial blob
        raise
    finally:
        _inflight_bytes -= counted


@router.post("/send", response_model=SendResponse)
@deps.limiter.limit(lambda: settings.rate_limit_send)
async def send(
    request: Request,
    kind: str = Form("text"),
    ttl: int | None = Form(None),
    one_shot: int = Form(0),
    text: str | None = Form(None),
    file: UploadFile | None = File(None),
    password: str | None = Form(None),
):
    """Create a clipboard entry.
    kind=text   → `text` form field
    kind=image  → `file` upload (image/*, verified by magic bytes)
    kind=file   → `file` upload (any type)
    Returns a 6-digit numeric retrieval code + QR code image.
    Content is hard-deleted after `ttl` seconds (or after first download when one_shot=1).
    Optional `password` field encrypts the content; the same password is
    required to retrieve it.
    Large files are streamed in chunks — not loaded fully into memory.
    """
    import bcrypt

    db = deps.get_db()
    storage = deps.get_storage()
    now = time.time()

    if kind not in ("text", "image", "file"):
        raise HTTPException(status_code=422, detail="kind must be text, image or file")

    ttl = ttl if ttl is not None else settings.default_ttl
    if not (settings.min_ttl <= ttl <= settings.max_ttl):
        raise HTTPException(
            status_code=422,
            detail=f"ttl must be between {settings.min_ttl} and {settings.max_ttl} seconds",
        )

    # Hash password if provided
    password_hash: str | None = None
    if password:
        password_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    filename: str | None = None
    content_type: str | None = None
    size: int = 0
    data: bytes = b""

    if kind == TEXT_KIND:
        if text is None or not text:
            raise HTTPException(status_code=422, detail="No text provided")
        data = text.encode("utf-8")
        content_type = "text/plain; charset=utf-8"
        size = len(data)
        if size > settings.max_upload_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Text exceeds the {settings.max_upload_bytes // (1024 * 1024)} MB limit",
            )
        quota = settings.max_total_bytes
        if quota and (await db.stats())["bytes"] + _inflight_bytes + size > quota:
            raise _quota_error(quota)
    else:
        if file is None or file.filename is None:
            raise HTTPException(status_code=422, detail="No file uploaded")
        # Stream upload directly to storage with size limit and magic verification
        object_key = f"{uuid.uuid4().hex}/{uuid.uuid4().hex}"
        size, content_type = await _stream_upload_with_validation(
            storage, file, object_key, settings.max_upload_bytes, kind
        )

        # Sanitize filename: strip path components, keep basename only.
        # file.filename is guaranteed to be non-None by the check above.
        raw_name = file.filename  # type: ignore - already checked for None above
        basename = pathlib.PurePath(raw_name).name
        # Remove dangerous characters that pathlib might not strip
        safe_name = "".join(
            c for c in basename if c not in ("/", "\\", ":", "*", "?", '"', "<", ">", "|")
        )
        filename = urllib.parse.quote(safe_name)

    if size == 0:
        raise HTTPException(status_code=422, detail="Empty content")

    # For text, we still need to store the blob
    if kind == TEXT_KIND:
        object_key = f"{uuid.uuid4().hex}/{uuid.uuid4().hex}"
        await storage.put(object_key, data, content_type)

    # Pick a free 6-digit code.
    #
    # NOTE: In production databases, add a UNIQUE constraint on the `code` column
    # so the conflict can be detected at the DB level, eliminating this retry loop.
    code: str | None = None
    for _ in range(settings.max_code_retries):
        candidate = _gen_code()
        existing = await db.get_item(candidate)
        if existing is None:
            code = candidate
            break
        if existing["expires_at"] < now:
            # Stale row not swept yet — reclaim it.
            await storage.delete(existing["object_key"])
            await db.delete_item(candidate)
            code = candidate
            break
    if code is None:
        await storage.delete(object_key)  # do not orphan the blob
        raise HTTPException(status_code=503, detail="Could not allocate a code, retry soon")

    try:
        await db.create_item(
            code=code,
            kind=kind,
            filename=filename,
            content_type=content_type,
            size=size,
            object_key=object_key,
            ttl=ttl,
            one_shot=bool(one_shot),
            password_hash=password_hash,
        )
        ip = client_ip(request)
        user_agent = request.headers.get("user-agent", "")
        await db.audit_log(action="create", code=code, ip=ip, user_agent=user_agent)
    except Exception as exc:
        # Roll back the blob if the metadata row could not be written.
        log.exception("failed to create item metadata, rolling back blob")
        await storage.delete(object_key)
        raise HTTPException(status_code=500, detail="Failed to store content") from exc

    # Generate QR code image for this entry
    qr_url = f"{settings.frontend_host}/?code={code}"
    qr_image = qrcode.make(qr_url, box_size=10, border=4)
    img_bytes = io.BytesIO()
    qr_image.save(img_bytes, format="PNG")

    # Invalidate stats cache since new item was created
    await cache.delete("stats:snapshot")
    return SendResponse(
        code=code,
        kind=kind,
        filename=filename,
        size=size,
        ttl=ttl,
        created_at=_iso(now),
        expires_at=_iso(now + ttl),
        one_shot=bool(one_shot),
        url="/",
        qr_code=base64.b64encode(img_bytes.getvalue()).decode("ascii"),  # base64 PNG
    )


def _enforce_lookup_guard(request: Request) -> str:
    """429 if this client keeps guessing unknown codes. Returns the client IP."""
    ip = client_ip(request)
    wait = lookup_guard.check(ip)
    if wait:
        raise HTTPException(
            status_code=429,
            detail="Too many failed lookups. Try again later.",
            headers={"Retry-After": str(wait)},
        )
    return ip


async def _live_item(code: str, ip: str):
    """Return a live item row, or raise 404/410/423.

    Lazy purge: expired or already-retrieved one-shot items are deleted here
    so the code can be reused.
    Checks lockout status and returns 423 if item is temporarily locked.
    """
    db = deps.get_db()
    row = await db.get_item(code)
    if row is None:
        lookup_guard.record_miss(ip)
        raise HTTPException(status_code=404, detail="No such code (it may have expired)")

    # Check lockout status
    is_locked, unlock_time = await db.is_locked(code)
    if is_locked:
        remaining = int(unlock_time - time.time()) if unlock_time else LOCKOUT_SECONDS
        raise HTTPException(
            status_code=423,
            detail=(
                f"Item temporarily locked due to failed attempts. Try again in {remaining} seconds."
            ),
            headers={"Retry-After": str(remaining)},
        )

    now = time.time()
    if row["expires_at"] < now or (row["one_shot"] and row["retrieved_at"] is not None):
        storage = deps.get_storage()
        await storage.delete(row["object_key"])
        await db.delete_item(row["code"])
        raise HTTPException(status_code=410, detail="This code has expired and was deleted")
    return row


def _password_matches(password: str, password_hash: str) -> bool:
    import bcrypt

    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:  # bcrypt rejects passwords longer than 72 bytes
        return False


async def _authorized_item(code: str, password: str | None, ip: str):
    """Return a live row the caller may access, or raise 401/404/410/423.

    The single gate for every endpoint that reads or deletes a protected item,
    so they all share one failed-attempt counter and lockout.
    """
    row = await _live_item(code, ip)
    if not row["password_hash"]:
        return row

    if password is None:
        raise HTTPException(
            status_code=401,
            detail="Password required for this item",
            headers={"WWW-Authenticate": "Bearer"},
        )
    db = deps.get_db()
    if not _password_matches(password, row["password_hash"]):
        # Wrong password — record failed attempt and lockout if threshold reached
        await db.increment_failed_attempt(code)
        attempts_row = await db.get_item(code)
        if attempts_row and attempts_row["failed_attempts"] >= MAX_FAILED_ATTEMPTS:
            raise HTTPException(
                status_code=423,
                detail=(
                    f"Too many failed attempts. Item locked for {LOCKOUT_SECONDS // 60} minutes."
                ),
                headers={"Retry-After": str(LOCKOUT_SECONDS)},
            )
        raise HTTPException(status_code=401, detail="Incorrect password")

    # Correct password — reset failed attempts
    await db.reset_failed_attempts(code)
    return row


@router.get("/retrieve/{code}", response_model=RetrieveResponse)
@deps.limiter.limit(lambda: settings.rate_limit_retrieve)
async def retrieve(
    request: Request,
    code: str,
    password: str | None = None,
):
    """Look up a code. Returns metadata + a download URL.

    For text entries the text body is included inline for instant display.
    If the item is password-protected, the password is accepted via the
    `X-Clip-Password` header (preferred) or the `password` query parameter
    (for backwards compatibility).
    """
    ip = _enforce_lookup_guard(request)
    if not _valid_code(code):
        raise HTTPException(status_code=400, detail="Invalid code format")
    # Prefer header; fall back to query param for backwards compat.
    pw = getattr(request.state, "clip_password", None) or password
    row = await _authorized_item(code, pw, ip)

    db = deps.get_db()
    user_agent = request.headers.get("user-agent", "")
    await db.audit_log(action="retrieve", code=code, ip=ip, user_agent=user_agent)

    # Burn-after-read for text entries: retrieving the body consumes the item.
    if row["one_shot"] and row["kind"] == TEXT_KIND:
        await deps.get_db().mark_retrieved(code)

    result = RetrieveResponse(
        item=info_from_row(row),
        file_url=f"/api/file/{code}",
        text=None,
    )
    if row["kind"] == TEXT_KIND:
        data = await deps.get_storage().get(row["object_key"])
        if data is not None:
            result.text = data.decode("utf-8", errors="replace")
    return result


@router.get("/item/{code}", response_model=ItemInfo)
@deps.limiter.limit(lambda: settings.rate_limit_retrieve)
async def item_info(request: Request, code: str, password: str | None = None):
    """Lightweight status check (used for live countdowns).

    If the item is password-protected, the password is accepted via the
    `X-Clip-Password` header (preferred) or the `password` query parameter
    (for backwards compatibility).
    """
    ip = _enforce_lookup_guard(request)
    if not _valid_code(code):
        raise HTTPException(status_code=400, detail="Invalid code format")
    pw = getattr(request.state, "clip_password", None) or password
    row = await _authorized_item(code, pw, ip)
    return info_from_row(row)


@router.get("/file/{code}")
@deps.limiter.limit(lambda: settings.rate_limit_file)
async def download_file(request: Request, code: str, password: str | None = None):
    """Stream the blob. One-shot entries are deleted after the download.

    If the item is password-protected, the password is accepted via the
    `X-Clip-Password` header (preferred) or the `password` query parameter
    (for backwards compatibility).
    """
    ip = _enforce_lookup_guard(request)
    if not _valid_code(code):
        raise HTTPException(status_code=400, detail="Invalid code format")
    pw = getattr(request.state, "clip_password", None) or password
    db = deps.get_db()
    row = await _authorized_item(code, pw, ip)
    storage = deps.get_storage()

    stream = await storage.stream(row["object_key"])
    if stream is None:
        raise HTTPException(status_code=404, detail="Object missing in storage")
    gen, size, content_type = stream
    if not content_type:
        content_type = row["content_type"] or "application/octet-stream"

    await db.increment_download(code)
    one_shot = bool(row["one_shot"])

    async def _payload():
        try:
            async for chunk in gen:
                yield chunk
        finally:
            if one_shot:
                # Burn after reading.
                try:
                    await storage.delete(row["object_key"])
                    await db.delete_item(code)
                except Exception:
                    safe_code = code.replace("\r", "").replace("\n", "")
                    log.exception("failed to delete one-shot item %s after download", safe_code)

    disposition = "inline" if row["kind"] in ("text", "image") else "attachment"
    filename = row["filename"] or f"{code}-clipboard"
    if urllib.parse.unquote(filename) != filename:
        filename = urllib.parse.unquote(filename)

    return StreamingResponse(
        _payload(),
        media_type=content_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{filename}"',
            "Content-Length": str(size),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/item/{code}")
@deps.limiter.limit(lambda: settings.rate_limit_delete)
async def delete_item(request: Request, code: str, password: str | None = None):
    """Delete a live entry immediately.

    The code is its capability; a password-protected item also needs the
    password via the `X-Clip-Password` header (preferred) or the
    `password` query parameter (for backwards compatibility).
    """
    ip = _enforce_lookup_guard(request)
    if not _valid_code(code):
        raise HTTPException(status_code=400, detail="Invalid code format")
    pw = getattr(request.state, "clip_password", None) or password
    db = deps.get_db()
    row = await _authorized_item(code, pw, ip)
    await deps.get_storage().delete(row["object_key"])
    await db.delete_item(code)
    user_agent = request.headers.get("user-agent", "")
    await db.audit_log(action="delete", code=code, ip=ip, user_agent=user_agent)
    await cache.delete("stats:snapshot")
    return Response(status_code=204)


@router.get("/stats", response_model=StatsResponse)
@deps.limiter.limit(lambda: settings.rate_limit_retrieve)
async def stats(request: Request):
    """Return active item count and total bytes (cached for 30 seconds)."""
    cached = await cache.get("stats:snapshot")
    if cached is not None:
        return StatsResponse(**cached)
    result = StatsResponse(**await deps.db.stats())
    await cache.set("stats:snapshot", result.model_dump(), ttl=CACHE_STATS_TTL)
    return result
