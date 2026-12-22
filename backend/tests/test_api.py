"""API endpoint tests for OpenClipboard.

Covers: send, retrieve, item info, file download, delete, stats, health.
"""

import base64
import io
import struct
import sys
import time
import zlib

import pytest


def _read_1bit_png(png: bytes) -> list[list[bool]]:
    """Strictly parse a 1-bit grayscale PNG into rows of pixels (True = black)."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    chunks, pos = [], 8
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos : pos + 4])
        tag_body = png[pos + 4 : pos + 8 + length]
        assert zlib.crc32(tag_body) == struct.unpack(">I", png[pos + 8 + length :][:4])[0]
        chunks.append((tag_body[:4], tag_body[4:]))
        pos += 12 + length
    assert [tag for tag, _ in chunks] == [b"IHDR", b"IDAT", b"IEND"]
    width, height, *fmt = struct.unpack(">IIBBBBB", chunks[0][1])
    assert fmt == [1, 0, 0, 0, 0]  # 1-bit grayscale, no interlace
    raw = zlib.decompress(chunks[1][1])
    stride = (width + 7) // 8 + 1
    assert len(raw) == stride * height
    rows = []
    for y in range(height):
        line = raw[y * stride : (y + 1) * stride]
        assert line[0] == 0  # filter type none
        rows.append([not line[1 + x // 8] >> (7 - x % 8) & 1 for x in range(width)])
    return rows


class TestSendEndpoint:
    """Tests for POST /api/send."""

    async def test_send_text_success(self, client):
        """Sending plain text returns a 6-digit code."""
        resp = await client.post(
            "/api/send",
            data={"kind": "text", "text": "hello world", "ttl": "300"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["code"]) == 6
        assert data["code"].isdigit()
        assert data["kind"] == "text"
        assert data["size"] == len("hello world")
        assert data["ttl"] == 300
        assert data["one_shot"] is False

    async def test_send_returns_qr_code_for_retrieve_url(self, client, monkeypatch):
        """The QR code is a valid PNG of <frontend_host>/?code=<code>, made without Pillow."""
        import qrcode

        from app.config import settings

        # Pillow is not a dependency: any import of it must fail here.
        monkeypatch.setitem(sys.modules, "PIL", None)
        monkeypatch.setitem(sys.modules, "qrcode.image.pil", None)

        resp = await client.post(
            "/api/send",
            files={"file": ("a.txt", io.BytesIO(b"qr me"), "text/plain")},
            data={"kind": "file"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["code"]) == 6 and data["code"].isdigit()
        pixels = _read_1bit_png(base64.b64decode(data["qr_code"], validate=True))

        expected = qrcode.QRCode(border=4)
        expected.add_data(f"{settings.frontend_host}/?code={data['code']}")
        modules = expected.get_matrix()
        assert pixels == [
            [dark for dark in row for _ in range(10)] for row in modules for _ in range(10)
        ]

    async def test_send_text_default_ttl(self, client):
        """Text send without ttl uses default."""
        resp = await client.post(
            "/api/send",
            data={"kind": "text", "text": "default ttl"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ttl"] == 300

    async def test_send_invalid_kind(self, client):
        """Invalid kind returns 422."""
        resp = await client.post(
            "/api/send",
            data={"kind": "invalid", "text": "x"},
        )
        assert resp.status_code == 422

    async def test_send_text_missing_text(self, client):
        """Text kind without text body returns 422."""
        resp = await client.post(
            "/api/send",
            data={"kind": "text"},
        )
        assert resp.status_code == 422

    async def test_send_ttl_out_of_range(self, client):
        """TTL below min or above max returns 422."""
        resp = await client.post(
            "/api/send",
            data={"kind": "text", "text": "x", "ttl": "10"},
        )
        assert resp.status_code == 422

        resp = await client.post(
            "/api/send",
            data={"kind": "text", "text": "x", "ttl": "999999"},
        )
        assert resp.status_code == 422

    async def test_send_one_shot(self, client):
        """One-shot text entry is consumed by the first retrieve."""
        resp = await client.post(
            "/api/send",
            data={"kind": "text", "text": "burn after read", "one_shot": "1"},
        )
        assert resp.status_code == 200
        code = resp.json()["code"]

        # First retrieve succeeds and returns the body
        resp = await client.get(f"/api/retrieve/{code}")
        assert resp.status_code == 200
        assert resp.json()["text"] == "burn after read"

        # Second retrieve returns 410 (consumed)
        resp = await client.get(f"/api/retrieve/{code}")
        assert resp.status_code == 410


class TestRetrieveEndpoint:
    """Tests for GET /api/retrieve/{code}."""

    async def test_retrieve_valid_code(self, client):
        """Retrieving a valid code returns the content."""
        send = await client.post(
            "/api/send",
            data={"kind": "text", "text": "retrieve me"},
        )
        code = send.json()["code"]

        resp = await client.get(f"/api/retrieve/{code}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["item"]["code"] == code
        assert data["text"] == "retrieve me"

    async def test_retrieve_invalid_format(self, client):
        """Anything but 6 digits returns 400."""
        for code in ("short", "12345", "1234567", "abcdef", "AAAAAAAAAAAA"):
            resp = await client.get(f"/api/retrieve/{code}")
            assert resp.status_code == 400, code

    async def test_retrieve_nonexistent_code(self, client):
        """Unknown 6-digit code returns 404."""
        resp = await client.get("/api/retrieve/000000")
        assert resp.status_code == 404

    async def test_retrieve_expired_code(self, client):
        """Expired code returns 410 and is lazily purged."""
        from app import deps

        send = await client.post(
            "/api/send",
            data={"kind": "text", "text": "soon expired", "ttl": "30"},
        )
        code = send.json()["code"]

        # Force expiry in the metadata store instead of sleeping for the TTL.
        await deps.db.execute(
            "UPDATE items SET expires_at = ? WHERE code = ?", (time.time() - 1, code)
        )

        resp = await client.get(f"/api/retrieve/{code}")
        assert resp.status_code == 410

        # The row was lazily purged, so it is now a plain 404.
        resp = await client.get(f"/api/retrieve/{code}")
        assert resp.status_code == 404


class TestItemInfoEndpoint:
    """Tests for GET /api/item/{code}."""

    async def test_item_info_valid(self, client):
        """Item info returns metadata for valid code."""
        send = await client.post(
            "/api/send",
            data={"kind": "text", "text": "info check"},
        )
        code = send.json()["code"]

        resp = await client.get(f"/api/item/{code}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["code"] == code
        assert data["kind"] == "text"

    async def test_item_info_invalid_format(self, client):
        """Invalid code format returns 400."""
        resp = await client.get("/api/item/abc")
        assert resp.status_code == 400


class TestFileDownloadEndpoint:
    """Tests for GET /api/file/{code}."""

    async def test_download_file(self, client):
        """Downloading a file returns the uploaded bytes."""
        content = b"file contents here"
        resp = await client.post(
            "/api/send",
            data={"kind": "file"},
            files={"file": ("test.txt", io.BytesIO(content), "text/plain")},
        )
        assert resp.status_code == 200
        code = resp.json()["code"]

        resp = await client.get(f"/api/file/{code}")
        assert resp.status_code == 200
        assert resp.content == content

    async def test_download_nonexistent(self, client):
        """Downloading unknown code returns 404."""
        resp = await client.get("/api/file/000000")
        assert resp.status_code == 404


class TestDeleteEndpoint:
    """Tests for DELETE /api/item/{code}."""

    async def test_delete_item(self, client):
        """Deleting an item returns 204 and makes it unretrievable."""
        send = await client.post(
            "/api/send",
            data={"kind": "text", "text": "to be deleted"},
        )
        code = send.json()["code"]

        resp = await client.delete(f"/api/item/{code}")
        assert resp.status_code == 204

        resp = await client.get(f"/api/retrieve/{code}")
        assert resp.status_code == 404


PASSWORD = "s3cret-pass"  # noqa: S105 - test fixture value
SECRET = b"protected file contents"

# Every endpoint that reads or deletes one item: (method, path, status on success)
GUARDED = [
    pytest.param("GET", "/api/file/{}", 200, id="download"),
    pytest.param("GET", "/api/item/{}", 200, id="info"),
    pytest.param("DELETE", "/api/item/{}", 204, id="delete"),
]


async def _send_protected(client, **extra):
    resp = await client.post(
        "/api/send",
        data={"kind": "file", "password": PASSWORD, **extra},
        files={"file": ("secret-name.txt", io.BytesIO(SECRET), "text/plain")},
    )
    assert resp.status_code == 200
    return resp.json()["code"]


class TestPasswordProtection:
    """A protected item needs its password on every endpoint, not only retrieve."""

    @pytest.mark.parametrize("method,path,ok", GUARDED)
    async def test_missing_or_wrong_password_is_rejected(self, client, method, path, ok):
        code = await _send_protected(client)
        url = path.format(code)

        for params in ({}, {"password": "wrong"}, {"password": ""}):
            resp = await client.request(method, url, params=params)
            assert resp.status_code == 401, params
            assert SECRET not in resp.content
            assert b"secret-name" not in resp.content

        # Nothing was deleted or burned, and the right password works.
        resp = await client.request(method, url, params={"password": PASSWORD})
        assert resp.status_code == ok
        if path.startswith("/api/file"):
            assert resp.content == SECRET

    async def test_delete_with_password_removes_item(self, client):
        code = await _send_protected(client)
        await client.delete(f"/api/item/{code}", params={"password": PASSWORD})
        resp = await client.get(f"/api/retrieve/{code}", params={"password": PASSWORD})
        assert resp.status_code == 404

    @pytest.mark.parametrize("method,path,ok", GUARDED)
    async def test_wrong_passwords_lock_the_item(self, client, method, path, ok):
        code = await _send_protected(client)
        url = path.format(code)

        for _ in range(4):
            resp = await client.request(method, url, params={"password": "wrong"})
            assert resp.status_code == 401
        resp = await client.request(method, url, params={"password": "wrong"})
        assert resp.status_code == 423
        assert resp.headers["Retry-After"] == "300"

        # Locked everywhere, even with the right password.
        for m, p in (
            ("GET", "/api/retrieve/{}"),
            ("GET", "/api/file/{}"),
            ("GET", "/api/item/{}"),
            ("DELETE", "/api/item/{}"),
        ):
            resp = await client.request(m, p.format(code), params={"password": PASSWORD})
            assert resp.status_code == 423, (m, p)

    async def test_attempts_are_counted_across_endpoints(self, client):
        code = await _send_protected(client)
        wrong = {"password": "wrong"}
        statuses = [
            (await client.get(f"/api/retrieve/{code}", params=wrong)).status_code,
            (await client.get(f"/api/file/{code}", params=wrong)).status_code,
            (await client.get(f"/api/item/{code}", params=wrong)).status_code,
            (await client.delete(f"/api/item/{code}", params=wrong)).status_code,
            (await client.get(f"/api/file/{code}", params=wrong)).status_code,
        ]
        assert statuses == [401, 401, 401, 401, 423]

    async def test_correct_password_resets_failed_attempts(self, client):
        code = await _send_protected(client)
        for _ in range(2):
            for _ in range(4):
                resp = await client.get(f"/api/file/{code}", params={"password": "wrong"})
                assert resp.status_code == 401
            resp = await client.get(f"/api/file/{code}", params={"password": PASSWORD})
            assert resp.status_code == 200

    async def test_wrong_password_does_not_burn_one_shot(self, client):
        code = await _send_protected(client, one_shot="1")
        await client.get(f"/api/file/{code}", params={"password": "wrong"})
        resp = await client.get(f"/api/file/{code}", params={"password": PASSWORD})
        assert resp.status_code == 200
        assert resp.content == SECRET
        resp = await client.get(f"/api/file/{code}", params={"password": PASSWORD})
        assert resp.status_code == 404

    async def test_over_long_password_is_just_wrong(self, client):
        """bcrypt rejects more than 72 bytes; that must not become a 500."""
        code = await _send_protected(client)
        resp = await client.get(f"/api/file/{code}", params={"password": "x" * 100})
        assert resp.status_code == 401

    async def test_reused_code_does_not_inherit_old_password_state(self, client, monkeypatch):
        """A cached row of an earlier item must not unlock a newer protected one."""
        from app.api import items

        monkeypatch.setattr(items, "_gen_code", lambda: "424242")
        await client.post("/api/send", data={"kind": "text", "text": "old", "one_shot": "1"})
        assert (await client.get("/api/retrieve/424242")).status_code == 200
        assert (await client.get("/api/retrieve/424242")).status_code == 410

        await client.post(
            "/api/send", data={"kind": "text", "text": "new secret", "password": PASSWORD}
        )
        resp = await client.get("/api/retrieve/424242")
        await client.delete("/api/item/424242", params={"password": PASSWORD})
        assert resp.status_code == 401


class TestStatsEndpoint:
    """Tests for GET /api/stats."""

    async def test_stats_returns_counts(self, client):
        """Stats returns active count and bytes."""
        await client.post(
            "/api/send",
            data={"kind": "text", "text": "stats test"},
        )

        resp = await client.get("/api/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert "active" in data
        assert "bytes" in data
        assert data["active"] >= 1


class TestHealthEndpoint:
    """Tests for GET /health."""

    async def test_health_ok(self, client):
        """Health endpoint returns ok status."""
        resp = await client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] in ("ok", "degraded")
        assert data["app"] == "OpenClipboard"


class TestSecurityHeaders:
    """Tests for security headers on all responses."""

    async def test_security_headers_present(self, client):
        """All responses include required security headers."""
        resp = await client.get("/health")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert resp.headers.get("X-Frame-Options") == "DENY"
        assert resp.headers.get("Referrer-Policy") == "no-referrer"
        assert "Content-Security-Policy" in resp.headers
        assert "Strict-Transport-Security" in resp.headers
