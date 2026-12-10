"""Streaming upload with a size cap and a total storage quota."""

from pathlib import Path

import pytest
from fastapi import HTTPException


class _FakeUpload:
    """UploadFile stand-in that records every read in a shared event log."""

    def __init__(self, chunks, events):
        self._chunks = list(chunks)
        self._events = events
        self.reads = 0

    async def read(self, n=-1):
        if not self._chunks:
            self._events.append("read-eof")
            return b""
        i = self.reads
        self.reads += 1
        self._events.append(f"read{i}")
        return self._chunks.pop(0)


class _FakeStorage:
    def __init__(self, events):
        self.events = events
        self.deleted = []
        self.stored = 0

    async def put_stream(self, key, stream, content_type):
        total = 0
        i = 0
        async for chunk in stream:
            self.events.append(f"store{i}")
            i += 1
            total += len(chunk)
        self.stored = total
        return total

    async def delete(self, key):
        self.deleted.append(key)


def _blob_files() -> int:
    from app.config import settings

    root = Path(settings.data_dir) / "blobs"
    return sum(1 for p in root.rglob("*") if p.is_file()) if root.exists() else 0


async def _used_bytes() -> int:
    from app import deps

    return (await deps.db.stats())["bytes"]


class TestStreamingUpload:
    async def test_chunks_reach_storage_before_the_file_is_fully_read(self, client):
        from app.api.items import _stream_upload_with_validation

        events: list[str] = []
        chunks = [b"a" * 65536] * 4
        storage = _FakeStorage(events)
        size, _ = await _stream_upload_with_validation(
            storage, _FakeUpload(chunks, events), "k/k", 10 * 1024 * 1024, "file"
        )
        assert size == 4 * 65536
        assert storage.stored == size
        # first chunk is stored before the second one is even read: not buffered in RAM
        assert events.index("store0") < events.index("read1")

    async def test_over_cap_stops_reading_and_removes_blob(self, client):
        from app.api.items import _stream_upload_with_validation

        events: list[str] = []
        up = _FakeUpload([b"a" * 65536] * 50, events)
        storage = _FakeStorage(events)
        with pytest.raises(HTTPException) as exc:
            await _stream_upload_with_validation(storage, up, "k/k", 200_000, "file")
        assert exc.value.status_code == 413
        assert up.reads <= 4  # stopped early, did not drain 50 chunks
        assert storage.deleted == ["k/k"]

    async def test_executable_rejected_and_blob_removed(self, client):
        from app.api.items import _stream_upload_with_validation

        events: list[str] = []
        storage = _FakeStorage(events)
        with pytest.raises(HTTPException) as exc:
            await _stream_upload_with_validation(
                storage, _FakeUpload([b"\x7fELF" + b"\0" * 100], events), "k/k", 10_000_000, "file"
            )
        assert exc.value.status_code == 422
        assert not any(e.startswith("store") for e in events)  # never written

    async def test_empty_upload_rejected_without_storing(self, client):
        from app.api.items import _stream_upload_with_validation

        events: list[str] = []
        storage = _FakeStorage(events)
        with pytest.raises(HTTPException) as exc:
            await _stream_upload_with_validation(
                storage, _FakeUpload([], events), "k/k", 1000, "file"
            )
        assert exc.value.status_code == 422
        assert not any(e.startswith("store") for e in events)

    async def test_inflight_counter_returns_to_zero(self, client):
        from app.api import items

        events: list[str] = []
        with pytest.raises(HTTPException):
            await items._stream_upload_with_validation(
                _FakeStorage(events), _FakeUpload([b"a" * 65536] * 5, events), "k/k", 1000, "file"
            )
        assert items._inflight_bytes == 0


class TestStorageQuota:
    async def test_text_over_quota_is_507(self, client, monkeypatch):
        from app.config import settings

        used = await _used_bytes()
        monkeypatch.setattr(settings, "max_total_bytes", used + 1000, raising=False)
        ok = await client.post("/api/send", data={"kind": "text", "text": "x" * 600})
        full = await client.post("/api/send", data={"kind": "text", "text": "y" * 600})
        assert ok.status_code == 200
        assert full.status_code == 507

    async def test_file_over_quota_is_507_and_leaves_no_blob(self, client, monkeypatch):
        from app.config import settings

        used = await _used_bytes()
        monkeypatch.setattr(settings, "max_total_bytes", used + 1000, raising=False)
        before = _blob_files()
        r = await client.post(
            "/api/send",
            data={"kind": "file"},
            files={"file": ("big.txt", b"z" * 5000, "text/plain")},
        )
        assert r.status_code == 507
        assert _blob_files() == before

    async def test_quota_zero_means_unlimited(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "max_total_bytes", 0, raising=False)
        r = await client.post("/api/send", data={"kind": "text", "text": "q" * 5000})
        assert r.status_code == 200

    async def test_oversize_text_is_413(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "max_upload_bytes", 100, raising=False)
        r = await client.post("/api/send", data={"kind": "text", "text": "t" * 500})
        assert r.status_code == 413

    async def test_rejected_image_leaves_no_blob(self, client):
        before = _blob_files()
        r = await client.post(
            "/api/send",
            data={"kind": "image"},
            files={"file": ("a.png", b"not an image at all", "image/png")},
        )
        assert r.status_code == 422
        assert _blob_files() == before


class TestMinioTempFile:
    """MinioStorage.put_stream must not leak its temp file."""

    class _Client:
        def __init__(self):
            self.put = []

        def put_object(self, bucket, key, fh, length, content_type):
            self.put.append((bucket, key, fh.read(), length, content_type))

    def _storage(self):
        from app.storage import MinioStorage

        st = MinioStorage.__new__(MinioStorage)
        st._client = self._Client()
        st._bucket = "b"
        return st

    async def test_temp_file_removed_on_success_and_on_stream_error(self, monkeypatch, tmp_path):
        import tempfile

        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        st = self._storage()

        async def good():
            yield b"abc"
            yield b"def"

        assert await st.put_stream("k", good(), "text/plain") == 6
        assert st._client.put == [("b", "k", b"abcdef", 6, "text/plain")]
        assert list(tmp_path.iterdir()) == []

        async def bad():
            yield b"abc"
            raise HTTPException(status_code=413, detail="too big")

        with pytest.raises(HTTPException):
            await st.put_stream("k2", bad(), "text/plain")
        assert list(tmp_path.iterdir()) == []
        assert len(st._client.put) == 1  # failed stream never reached MinIO
