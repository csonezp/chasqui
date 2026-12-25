import pytest
from fastapi.testclient import TestClient

from chasqui.cli import validate_bind
from chasqui.config import Files
from chasqui.server.app import create_app
from chasqui.server.auth import COOKIE_NAME, AuthManager


def test_web_auth_lifecycle_and_route_protection(tmp_path):
    app = create_app(tmp_path / "data")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Disabled by default -> everything accessible on loopback
        assert client.get("/api/v1/auth/session").json() == {"enabled": False, "authenticated": True}
        assert client.get("/api/v1/dashboard").status_code == 200

        # Reject short password
        assert client.put("/api/v1/auth/password", json={"enabled": True, "new_password": "short"}).status_code == 422

        # Enable strong password -> sets session cookie for current client
        res = client.put("/api/v1/auth/password", json={"enabled": True, "new_password": "runner-secret-2026"})
        assert res.status_code == 200
        assert res.json() == {"enabled": True, "authenticated": True}
        cookie_v1 = res.cookies.get(COOKIE_NAME)
        assert cookie_v1

        # Fresh unauthenticated client must receive 401 across ALL sensitive API routes
        anon = TestClient(app, base_url="http://127.0.0.1")
        assert anon.get("/api/v1/health").status_code == 200
        assert anon.get("/api/v1/auth/session").json() == {"enabled": True, "authenticated": False}
        for protected in (
            "/api/v1/bootstrap",
            "/api/v1/dashboard",
            "/api/v1/activities",
            "/api/v1/activities/missing/series",
            "/api/v1/activities/missing/track",
            "/api/v1/reports",
            "/api/v1/diagnostics",
            "/api/v1/tasks/missing/events",
        ):
            assert anon.get(protected).status_code == 401, protected

        # Login with valid password grants access
        login_res = anon.post("/api/v1/auth/login", json={"password": "runner-secret-2026"})
        assert login_res.status_code == 200
        cookie_other = login_res.cookies.get(COOKIE_NAME)
        assert anon.get("/api/v1/dashboard").status_code == 200

        # Password rotation immediately invalidates prior cookies via session_version bump
        rot = client.put(
            "/api/v1/auth/password",
            json={
                "enabled": True,
                "current_password": "runner-secret-2026",
                "new_password": "new-marathon-password",
            },
        )
        assert rot.status_code == 200
        # Old cookie on `anon` is immediately rejected
        anon.cookies.set(COOKIE_NAME, cookie_other)
        assert anon.get("/api/v1/dashboard").status_code == 401
        assert anon.get("/api/v1/auth/session").json() == {"enabled": True, "authenticated": False}

        # Logout invalidates active session too
        cookie_v2 = rot.cookies.get(COOKIE_NAME)
        assert client.post("/api/v1/auth/logout").status_code == 200
        client.cookies.set(COOKIE_NAME, cookie_v2)
        assert client.get("/api/v1/dashboard").status_code == 401

        # Re-login with new password and disable password protection
        client.cookies.clear()
        assert client.post("/api/v1/auth/login", json={"password": "new-marathon-password"}).status_code == 200
        off = client.put("/api/v1/auth/password", json={"enabled": False, "current_password": "new-marathon-password"})
        assert off.status_code == 200
        assert off.json() == {"enabled": False, "authenticated": True}
        assert anon.get("/api/v1/dashboard").status_code == 200


def test_login_brute_force_rate_limit(tmp_path):
    app = create_app(tmp_path / "data")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.put("/api/v1/auth/password", json={"enabled": True, "new_password": "correct-password-1"}).status_code == 200
        client.post("/api/v1/auth/logout")
        for _ in range(5):
            r = client.post("/api/v1/auth/login", json={"password": "wrong-password"})
            assert r.status_code == 401
        # 6th attempt must be rate-limited even with correct password
        blocked = client.post("/api/v1/auth/login", json={"password": "correct-password-1"})
        assert blocked.status_code == 429


def test_cli_validate_bind_refuses_insecure_non_loopback(tmp_path):
    files = Files(tmp_path / "data")
    # Loopback always allowed without password
    validate_bind("127.0.0.1", False, files)
    validate_bind("localhost", False, files)
    validate_bind("::1", False, files)

    # Non-loopback refused when password is off
    with pytest.raises(SystemExit):
        validate_bind("0.0.0.0", False, files)
    with pytest.raises(SystemExit):
        validate_bind("192.168.1.20", False, files)

    # Explicit override allowed
    validate_bind("0.0.0.0", True, files)

    # Enabling password allows non-loopback without --allow-insecure-lan
    mgr = AuthManager(files)
    mgr.set_password("lan-safe-passphrase")
    validate_bind("0.0.0.0", False, files)
