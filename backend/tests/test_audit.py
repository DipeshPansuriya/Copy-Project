"""Tests for audit logging functionality."""
import pytest

from app.db import Database


class TestAuditLog:
    """Verify audit_log table and method."""

    @pytest.fixture
    def db(self, tmp_path):
        path = str(tmp_path / "test_audit.db")
        return Database(path)

    @pytest.fixture(autouse=True)
    async def setup(self, db):
        await db.connect()
        yield
        await db.close()

    async def test_audit_log_table_exists(self, db):
        """Audit log table should exist."""
        rows = await db.query(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='audit_log'"
        )
        assert len(rows) > 0

    async def test_audit_log_index_exists(self, db):
        """Index should exist for timestamp column."""
        rows = await db.query(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_audit_log_timestamp'"
        )
        assert len(rows) > 0

    async def test_audit_log_insert(self, db):
        """audit_log() should insert a record."""
        await db.audit_log(action="create", code="123456", ip="127.0.0.1", user_agent="test")
        rows = await db.query(
            "SELECT * FROM audit_log WHERE action=? AND code=?", ("create", "123456")
        )
        assert len(rows) == 1
        assert rows[0]["ip_address"] == "127.0.0.1"
        assert rows[0]["user_agent"] == "test"

    async def test_audit_log_multiple_entries(self, db):
        """Multiple audit entries should be stored."""
        await db.audit_log(action="create", code="111111")
        await db.audit_log(action="retrieve", code="111111")
        rows = await db.query(
            "SELECT COUNT(*) as cnt FROM audit_log WHERE code=?", ("111111",)
        )
        assert rows[0]["cnt"] == 2

    async def test_audit_log_empty(self, db):
        """No entries should exist initially."""
        rows = await db.query("SELECT COUNT(*) as cnt FROM audit_log")
        assert rows[0]["cnt"] == 0


class TestListAudit:
    """list_audit() is the backend-neutral read used by GET /admin/audit."""

    async def test_list_audit_newest_first_with_limit(self, tmp_path):
        db = Database(str(tmp_path / "la.db"))
        await db.connect()
        try:
            await db.audit_log(action="create", code="1", ip="1.1.1.1", user_agent="ua")
            await db.audit_log(action="retrieve", code="1")
            rows = await db.list_audit(1)
            assert len(rows) == 1 and rows[0]["action"] == "retrieve"
            rows = await db.list_audit(10)
            assert set(rows[0]) == {"action", "code", "ip_address", "timestamp", "user_agent"}
        finally:
            await db.close()
