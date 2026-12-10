"""PostgreSQL backend parity (audit log). Runs only when CLIP_TEST_PG_DSN is set to
the DSN of a throwaway test database (its items/audit_log tables are dropped)."""

import os

import pytest

PG_DSN = os.environ.get("CLIP_TEST_PG_DSN")
TEST_ADMIN_PASSWORD = "test-password-123"  # pragma: allowlist secret  # noqa: S105 - test fixture
pytestmark = pytest.mark.skipif(not PG_DSN, reason="CLIP_TEST_PG_DSN not set (no test Postgres)")


@pytest.fixture
async def pg_db():
    import asyncpg

    from app.db_postgres import Database

    conn = await asyncpg.connect(PG_DSN)
    await conn.execute("DROP TABLE IF EXISTS items, audit_log")
    await conn.close()
    db = Database(dsn=PG_DSN)
    await db.connect()
    yield db
    await db.close()


class TestPostgresAuditLog:
    async def test_audit_table_and_index_exist(self, pg_db):
        rows = await pg_db.query("SELECT tablename FROM pg_tables WHERE tablename = 'audit_log'")
        assert rows
        idx = await pg_db.query(
            "SELECT indexname FROM pg_indexes WHERE indexname = 'idx_audit_log_timestamp'"
        )
        assert idx

    async def test_audit_log_roundtrip_matches_sqlite_shape(self, pg_db):
        await pg_db.audit_log(action="create", code="123456", ip="203.0.113.1", user_agent="ua")
        await pg_db.audit_log(action="retrieve", code="123456")
        rows = await pg_db.list_audit(10)
        assert [r["action"] for r in rows] == ["retrieve", "create"]  # newest first
        assert set(rows[0]) == {"action", "code", "ip_address", "timestamp", "user_agent"}
        assert rows[1]["ip_address"] == "203.0.113.1"
        assert rows[1]["user_agent"] == "ua"

    async def test_list_audit_respects_limit(self, pg_db):
        for _ in range(5):
            await pg_db.audit_log(action="create", code="1")
        assert len(await pg_db.list_audit(3)) == 3


class TestPostgresEndToEnd:
    async def test_send_and_admin_audit_work_on_postgres(self, monkeypatch):
        import asyncpg
        from httpx import ASGITransport, AsyncClient

        from app.config import Settings, settings
        from app.main import app

        conn = await asyncpg.connect(PG_DSN)
        await conn.execute("DROP TABLE IF EXISTS items, audit_log")
        await conn.close()

        monkeypatch.setattr(settings, "db_backend", "postgres", raising=False)
        monkeypatch.setattr(Settings, "pg_dsn", property(lambda self: PG_DSN))
        monkeypatch.setattr(settings, "admin_enabled", True, raising=False)
        monkeypatch.setattr(settings, "admin_username", "testadmin", raising=False)
        monkeypatch.setattr(settings, "admin_password", TEST_ADMIN_PASSWORD, raising=False)

        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as c:
                sent = await c.post("/api/send", data={"kind": "text", "text": "pg hello"})
                assert sent.status_code == 200, sent.text
                code = sent.json()["code"]
                got = await c.get(f"/api/retrieve/{code}")
                assert got.status_code == 200 and got.json()["text"] == "pg hello"

                tok = (
                    await c.post(
                        "/admin/login",
                        data={"username": "testadmin", "password": TEST_ADMIN_PASSWORD},
                    )
                ).json()["token"]
                aud = await c.get("/admin/audit", headers={"Authorization": f"Bearer {tok}"})
                assert aud.status_code == 200, aud.text
                actions = [r["action"] for r in aud.json()["audit"] if r["code"] == code]
                assert set(actions) == {"create", "retrieve"}

                ent = await c.get("/admin/entries", headers={"Authorization": f"Bearer {tok}"})
                assert ent.status_code == 200
