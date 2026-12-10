"""Per-client backoff on repeated failed code lookups (6-digit code guessing)."""

import pytest


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _guard(clock, **kw):
    from app.lookup_guard import LookupGuard

    params = {"max_misses": 3, "window": 300, "base_block": 60, "max_block": 3600, "clock": clock}
    params.update(kw)
    return LookupGuard(**params)


class TestLookupGuardUnit:
    def test_blocks_after_max_misses(self):
        c = _Clock()
        g = _guard(c)
        for _ in range(2):
            g.record_miss("1.1.1.1")
        assert g.check("1.1.1.1") == 0
        g.record_miss("1.1.1.1")
        assert 0 < g.check("1.1.1.1") <= 60

    def test_other_clients_unaffected(self):
        g = _guard(_Clock())
        for _ in range(3):
            g.record_miss("1.1.1.1")
        assert g.check("2.2.2.2") == 0

    def test_block_expires_and_backoff_doubles(self):
        c = _Clock()
        g = _guard(c)
        for _ in range(3):
            g.record_miss("a")
        assert g.check("a") == 60
        c.t += 61
        assert g.check("a") == 0
        for _ in range(3):
            g.record_miss("a")
        assert g.check("a") == 120  # second strike doubles
        c.t += 121
        for _ in range(3):
            g.record_miss("a")
        assert g.check("a") == 240

    def test_backoff_is_capped(self):
        c = _Clock()
        g = _guard(c, max_block=100)
        for _ in range(6):
            for _ in range(3):
                g.record_miss("a")
            c.t += g.check("a") + 1
        for _ in range(3):
            g.record_miss("a")
        assert g.check("a") == 100

    def test_misses_outside_window_do_not_add_up(self):
        c = _Clock()
        g = _guard(c, window=300)
        g.record_miss("a")
        g.record_miss("a")
        c.t += 301
        g.record_miss("a")
        assert g.check("a") == 0

    def test_memory_is_bounded(self):
        g = _guard(_Clock(), max_entries=50)
        for i in range(500):
            g.record_miss(f"10.0.{i // 250}.{i % 250}")
        assert len(g._state) <= 50


@pytest.fixture(autouse=True)
def _reset():
    from app import lookup_guard

    lookup_guard.guard.reset()
    yield
    lookup_guard.guard.reset()


async def _unused_codes(n):
    from app import deps

    out = []
    for i in range(1, 1000):
        code = f"{i:06d}"
        if await deps.db.get_item(code) is None:
            out.append(code)
        if len(out) == n:
            break
    return out


class TestLookupGuardApi:
    async def test_repeated_misses_then_429_with_retry_after(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "lookup_max_misses", 3, raising=False)
        codes = await _unused_codes(5)
        statuses = [(await client.get(f"/api/retrieve/{c}")).status_code for c in codes[:3]]
        assert statuses == [404, 404, 404]
        r = await client.get(f"/api/retrieve/{codes[3]}")
        assert r.status_code == 429
        assert int(r.headers["retry-after"]) >= 1

    async def test_blocked_client_cannot_use_any_code_endpoint(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "lookup_max_misses", 2, raising=False)
        send = await client.post("/api/send", data={"kind": "text", "text": "guard"})
        good = send.json()["code"]
        codes = await _unused_codes(2)
        for c in codes:
            await client.get(f"/api/retrieve/{c}")
        for method, path in (
            ("GET", f"/api/retrieve/{good}"),
            ("GET", f"/api/item/{good}"),
            ("GET", f"/api/file/{good}"),
            ("DELETE", f"/api/item/{good}"),
        ):
            r = await client.request(method, path)
            assert r.status_code == 429, (method, path)

    async def test_other_client_ip_unaffected(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "lookup_max_misses", 2, raising=False)
        monkeypatch.setattr(settings, "trusted_proxies", "127.0.0.1", raising=False)
        codes = await _unused_codes(3)
        for c in codes[:2]:
            await client.get(f"/api/retrieve/{c}", headers={"X-Forwarded-For": "203.0.113.50"})
        blocked = await client.get(
            f"/api/retrieve/{codes[2]}", headers={"X-Forwarded-For": "203.0.113.50"}
        )
        other = await client.get(
            f"/api/retrieve/{codes[2]}", headers={"X-Forwarded-For": "203.0.113.51"}
        )
        assert blocked.status_code == 429
        assert other.status_code == 404

    async def test_successful_lookups_never_count(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "lookup_max_misses", 2, raising=False)
        code = (await client.post("/api/send", data={"kind": "text", "text": "ok"})).json()["code"]
        for _ in range(6):
            assert (await client.get(f"/api/item/{code}")).status_code == 200

    async def test_malformed_code_is_not_a_guess(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "lookup_max_misses", 2, raising=False)
        for _ in range(4):
            assert (await client.get("/api/retrieve/abc")).status_code == 400
