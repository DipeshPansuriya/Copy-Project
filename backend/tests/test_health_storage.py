"""/health must really probe blob storage, not return a constant."""


class TestHealthStorageProbe:
    async def test_ok_when_storage_reachable(self, client, monkeypatch):
        from app import deps

        calls = []
        orig = deps.storage.stat

        async def spy(key):
            calls.append(key)
            return await orig(key)

        monkeypatch.setattr(deps.storage, "stat", spy)
        body = (await client.get("/health")).json()
        assert calls, "health must call storage.stat"
        assert body["blob_storage"] == "ok"
        assert body["status"] == "ok"

    async def test_degraded_when_storage_raises(self, client, monkeypatch):
        from app import deps

        async def boom(key):
            raise ConnectionError("minio down")

        monkeypatch.setattr(deps.storage, "stat", boom)
        resp = await client.get("/health")
        body = resp.json()
        assert body["blob_storage"] == "error"
        assert body["status"] == "degraded"
        assert "minio down" not in resp.text  # no error text leaks

    async def test_degraded_when_storage_hangs(self, client, monkeypatch):
        import asyncio

        from app import deps

        async def hang(key):
            await asyncio.sleep(30)

        monkeypatch.setattr(deps, "STORAGE_PROBE_TIMEOUT", 0.05, raising=False)
        monkeypatch.setattr(deps.storage, "stat", hang)
        body = (await client.get("/health")).json()
        assert body["blob_storage"] == "error"
