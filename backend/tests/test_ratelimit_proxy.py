"""Rate-limit 429 handler on the real app, and trusted-proxy client IP."""

import pytest
from starlette.requests import Request


def _req(peer: str | None, xff: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
        "client": (peer, 1234) if peer else None,
        "query_string": b"",
    }
    return Request(scope)


class TestClientIp:
    def _set(self, monkeypatch, value: str):
        from app.config import settings

        monkeypatch.setattr(settings, "trusted_proxies", value, raising=False)

    def test_no_trusted_proxy_ignores_forwarded_for(self, monkeypatch):
        from app.clientip import client_ip

        self._set(monkeypatch, "")
        assert client_ip(_req("10.0.0.5", "1.2.3.4")) == "10.0.0.5"

    def test_untrusted_peer_cannot_spoof(self, monkeypatch):
        from app.clientip import client_ip

        self._set(monkeypatch, "172.17.0.1")
        assert client_ip(_req("8.8.8.8", "1.2.3.4")) == "8.8.8.8"

    def test_trusted_peer_uses_forwarded_client(self, monkeypatch):
        from app.clientip import client_ip

        self._set(monkeypatch, "172.17.0.1")
        assert client_ip(_req("172.17.0.1", "203.0.113.9")) == "203.0.113.9"

    def test_rightmost_untrusted_wins_over_spoofed_left(self, monkeypatch):
        from app.clientip import client_ip

        self._set(monkeypatch, "172.17.0.0/16, 10.0.0.2")
        # client-supplied "6.6.6.6" is on the left; nginx appended the real client
        assert client_ip(_req("172.17.0.1", "6.6.6.6, 203.0.113.9, 10.0.0.2")) == "203.0.113.9"

    def test_trusted_peer_without_header_falls_back_to_peer(self, monkeypatch):
        from app.clientip import client_ip

        self._set(monkeypatch, "172.17.0.1")
        assert client_ip(_req("172.17.0.1")) == "172.17.0.1"

    def test_garbage_forwarded_value_falls_back_to_peer(self, monkeypatch):
        from app.clientip import client_ip

        self._set(monkeypatch, "172.17.0.1")
        assert client_ip(_req("172.17.0.1", "not-an-ip")) == "172.17.0.1"

    def test_no_client_is_unknown(self, monkeypatch):
        from app.clientip import client_ip

        self._set(monkeypatch, "")
        assert client_ip(_req(None)) == "unknown"

    @pytest.mark.parametrize("bad", ["*", "0.0.0.0/0", "::/0", "nonsense"])
    def test_wildcard_or_invalid_trusted_proxies_rejected(self, bad):
        from app.clientip import parse_trusted_proxies

        with pytest.raises(ValueError):
            parse_trusted_proxies(bad)


class TestRealAppRateLimit:
    async def test_over_limit_is_429_not_500(self, client, monkeypatch):
        from app import deps
        from app.config import settings

        monkeypatch.setattr(settings, "rate_limit_send", "2/minute", raising=False)
        deps.limiter.reset()
        try:
            codes = []
            for i in range(3):
                r = await client.post("/api/send", data={"kind": "text", "text": f"rl {i}"})
                codes.append(r.status_code)
            assert codes == [200, 200, 429]
            assert r.json() == {"detail": "Rate limit exceeded"}
            assert int(r.headers["retry-after"]) >= 1
        finally:
            deps.limiter.reset()

    async def test_limit_is_keyed_on_trusted_client_ip(self, client, monkeypatch):
        """Behind a trusted proxy each real client gets its own bucket."""
        from app import deps
        from app.config import settings

        monkeypatch.setattr(settings, "rate_limit_send", "1/minute", raising=False)
        monkeypatch.setattr(settings, "trusted_proxies", "127.0.0.1", raising=False)
        deps.limiter.reset()
        try:
            a1 = await client.post(
                "/api/send",
                data={"kind": "text", "text": "a"},
                headers={"X-Forwarded-For": "203.0.113.1"},
            )
            b1 = await client.post(
                "/api/send",
                data={"kind": "text", "text": "b"},
                headers={"X-Forwarded-For": "203.0.113.2"},
            )
            a2 = await client.post(
                "/api/send",
                data={"kind": "text", "text": "c"},
                headers={"X-Forwarded-For": "203.0.113.1"},
            )
            assert (a1.status_code, b1.status_code, a2.status_code) == (200, 200, 429)
        finally:
            deps.limiter.reset()

    async def test_spoofed_forwarded_for_does_not_bypass_limit(self, client, monkeypatch):
        """Without a trusted proxy, rotating X-Forwarded-For must not mint new buckets."""
        from app import deps
        from app.config import settings

        monkeypatch.setattr(settings, "rate_limit_send", "1/minute", raising=False)
        monkeypatch.setattr(settings, "trusted_proxies", "", raising=False)
        deps.limiter.reset()
        try:
            r1 = await client.post(
                "/api/send",
                data={"kind": "text", "text": "a"},
                headers={"X-Forwarded-For": "9.9.9.1"},
            )
            r2 = await client.post(
                "/api/send",
                data={"kind": "text", "text": "b"},
                headers={"X-Forwarded-For": "9.9.9.2"},
            )
            assert (r1.status_code, r2.status_code) == (200, 429)
        finally:
            deps.limiter.reset()

    async def test_audit_log_records_trusted_client_ip(self, client, monkeypatch):
        from app import deps
        from app.config import settings

        monkeypatch.setattr(settings, "trusted_proxies", "127.0.0.1", raising=False)
        r = await client.post(
            "/api/send",
            data={"kind": "text", "text": "ip"},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
        code = r.json()["code"]
        rows = [
            r
            for r in await deps.db.list_audit(1000)
            if r["code"] == code and r["action"] == "create"
        ]
        assert rows[0]["ip_address"] == "198.51.100.7"
