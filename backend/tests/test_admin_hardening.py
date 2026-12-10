"""Admin hardening: off by default, strong password required, header-only token."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
TEST_ADMIN_PASSWORD = "test-password-123"  # pragma: allowlist secret  # noqa: S105 - test fixture


def _fresh_settings(**env) -> str:
    """Import app.config in a clean interpreter with only the given CLIP_* env."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("CLIP_")}
    clean.update(env)
    code = (
        "from app.config import settings;"
        "print(settings.admin_enabled, repr(settings.admin_password))"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv: this interpreter and a literal -c snippet
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env={**clean, "PYTHONPATH": str(BACKEND)},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


class TestAdminDefaults:
    def test_admin_off_and_no_default_password_when_env_unset(self):
        assert _fresh_settings() == "False ''"


class TestAdminPasswordValidation:
    @pytest.mark.parametrize(
        "password",
        [
            "",
            "admin",
            "password",
            "changeme",
            "ChangeThisToAStrongPassword123!",
            "changethis-please-12345",
            "short1!",
            "aaaaaaaaaaaa",
            "testadmin-testadmin",
        ],
    )
    def test_weak_or_placeholder_rejected(self, password):
        from app.config import AdminConfigError, validate_admin_config

        with pytest.raises(AdminConfigError):
            validate_admin_config(True, "testadmin", password)

    def test_strong_password_accepted(self):
        from app.config import validate_admin_config

        validate_admin_config(True, "testadmin", "k9#Tq-4vLz0pRw2x")

    def test_disabled_admin_is_not_validated(self):
        from app.config import validate_admin_config

        validate_admin_config(False, "admin", "admin")

    def test_empty_username_rejected(self):
        from app.config import AdminConfigError, validate_admin_config

        with pytest.raises(AdminConfigError):
            validate_admin_config(True, "", "k9#Tq-4vLz0pRw2x")

    async def test_app_refuses_to_start_with_weak_admin_password(self, monkeypatch):
        from app.config import AdminConfigError, settings
        from app.main import app

        monkeypatch.setattr(settings, "admin_enabled", True, raising=False)
        monkeypatch.setattr(settings, "admin_password", "admin", raising=False)
        with pytest.raises(AdminConfigError):
            async with app.router.lifespan_context(app):
                pass


class TestAdminTokenHeaderOnly:
    @pytest.fixture
    async def admin_client(self, monkeypatch):
        from httpx import ASGITransport, AsyncClient

        from app.config import settings
        from app.main import app

        monkeypatch.setattr(settings, "admin_enabled", True, raising=False)
        monkeypatch.setattr(settings, "admin_username", "testadmin", raising=False)
        monkeypatch.setattr(settings, "admin_password", TEST_ADMIN_PASSWORD, raising=False)
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
                yield ac

    async def _token(self, c) -> str:
        r = await c.post(
            "/admin/login", data={"username": "testadmin", "password": TEST_ADMIN_PASSWORD}
        )
        return r.json()["token"]

    async def test_query_token_rejected(self, admin_client):
        token = await self._token(admin_client)
        r = await admin_client.get(f"/admin/health?token={token}")
        assert r.status_code == 401

    async def test_header_token_still_works(self, admin_client):
        token = await self._token(admin_client)
        r = await admin_client.get("/admin/health", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200

    async def test_logout_ignores_query_token(self, admin_client):
        token = await self._token(admin_client)
        await admin_client.post(f"/admin/logout?token={token}")
        r = await admin_client.get("/admin/health", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
