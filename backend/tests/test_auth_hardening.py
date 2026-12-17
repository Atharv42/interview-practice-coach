"""WP1 auth hardening: roles, revocation, disable, rate limits, admin, WS message auth."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.auth import get_user_repo
from app.api.sessions import get_session_repo
from app.main import app
from app.security import create_access_token
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.session_repository import SessionRepository
from app.storage.user_repository import AuditRepository, UserRepository

PASSWORD = "Password123!"


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "auth.db"
    monkeypatch.setenv("PRACTICE_COACH_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPLOAD_TEMP_DIR", str(tmp_path / "up"))
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("AUTH_SECRET", "unit-test-signing-secret")
    monkeypatch.setenv("BETA_ACCESS_TOKEN", "invite-2026")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_ACCESS", "false")
    monkeypatch.setenv("ALLOW_OPEN_REGISTRATION", "true")
    monkeypatch.setenv("ADMIN_EMAILS", "boss@example.com")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://app.example.com")
    reset_database()
    db = Database(db_path=str(db_path))
    u_repo = UserRepository(db=db)
    app.dependency_overrides[get_user_repo] = lambda: u_repo
    app.dependency_overrides[get_session_repo] = lambda: SessionRepository(db=db)
    with TestClient(app) as client:
        yield {"client": client, "db": db, "users": u_repo, "monkeypatch": monkeypatch}
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def _register(client, email):
    res = client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert res.status_code == 201, res.text
    return res.json()


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_schema_v3_adds_user_columns_and_audit_log(env):
    assert env["db"].get_schema_version() == CURRENT_SCHEMA_VERSION >= 3
    with env["db"].connection() as conn:
        cols = {c["name"] for c in conn.execute("PRAGMA table_info(users)").fetchall()}
        assert {"role", "status", "token_version"} <= cols
        conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()


def test_v2_database_upgrades_to_v3_without_data_loss(tmp_path):
    import sqlite3

    path = tmp_path / "legacy.db"
    raw = sqlite3.connect(path)
    raw.executescript(
        """
        CREATE TABLE users (user_id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        INSERT INTO users VALUES ('usr_old', 'old@example.com', 'x', '2026-01-01T00:00:00');
        INSERT INTO schema_migrations VALUES (1, 'a'), (2, 'b');
        """
    )
    raw.commit()
    raw.close()
    db = Database(db_path=str(path))
    user = UserRepository(db=db).get_user_by_id("usr_old")
    assert user and user.role == "candidate" and user.status == "active"
    assert user.token_version == 0
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION
    db.close()


def test_register_returns_role_and_me_reports_it(env):
    c = env["client"]
    cand = _register(c, "cand@example.com")
    assert cand["role"] == "candidate"
    me = c.get("/api/v1/auth/me", headers=_auth(cand["access_token"])).json()
    assert me == {"owner_id": cand["user_id"], "role": "candidate", "user_id": cand["user_id"]}

    boss = _register(c, "boss@example.com")
    assert boss["role"] == "admin"
    entries, _ = AuditRepository(env["db"]).list_entries()
    assert entries[0]["action"] == "user.role_bootstrap"


def test_invalid_credentials_and_unknown_user_rejected(env):
    c = env["client"]
    _register(c, "a@example.com")
    bad = c.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "wrong-pass"})
    assert bad.status_code == 401
    ghost = c.post("/api/v1/auth/login", json={"email": "no@example.com", "password": PASSWORD})
    assert ghost.status_code == 401
    assert bad.json()["detail"] == ghost.json()["detail"]


def test_logout_revokes_existing_tokens(env):
    c = env["client"]
    tok = _register(c, "out@example.com")["access_token"]
    assert c.get("/api/v1/sessions", headers=_auth(tok)).status_code == 200
    assert c.post("/api/v1/auth/logout", headers=_auth(tok)).json()["revoked"] is True
    assert c.get("/api/v1/sessions", headers=_auth(tok)).status_code == 401
    fresh = c.post("/api/v1/auth/login", json={"email": "out@example.com", "password": PASSWORD})
    assert c.get("/api/v1/sessions", headers=_auth(fresh.json()["access_token"])).status_code == 200


def test_change_password_rotates_tokens(env):
    c = env["client"]
    old = _register(c, "pw@example.com")["access_token"]
    wrong = c.post(
        "/api/v1/auth/change-password",
        headers=_auth(old),
        json={"current_password": "nope", "new_password": "NewPassword456!"},
    )
    assert wrong.status_code == 401
    ok = c.post(
        "/api/v1/auth/change-password",
        headers=_auth(old),
        json={"current_password": PASSWORD, "new_password": "NewPassword456!"},
    )
    assert ok.status_code == 200
    assert c.get("/api/v1/sessions", headers=_auth(old)).status_code == 401
    assert c.get("/api/v1/sessions", headers=_auth(ok.json()["access_token"])).status_code == 200
    relog = c.post("/api/v1/auth/login", json={"email": "pw@example.com", "password": PASSWORD})
    assert relog.status_code == 401


def test_expired_and_forged_tokens_rejected(env):
    c = env["client"]
    user = _register(c, "exp@example.com")
    forged = create_access_token(user["user_id"], "exp@example.com", role="admin", token_version=0)
    tampered = forged[:-3] + ("AAA" if not forged.endswith("AAA") else "BBB")
    assert c.get("/api/v1/sessions", headers=_auth(tampered)).status_code == 401

    import time as _time

    real_time = _time.time
    env["monkeypatch"].setattr("app.security.time.time", lambda: real_time() + 2 * 86400)
    assert c.get("/api/v1/sessions", headers=_auth(user["access_token"])).status_code == 401


def test_role_claim_in_token_is_not_trusted(env):
    """A validly signed token claiming admin is still checked against the stored role."""
    c = env["client"]
    user = _register(c, "sneaky@example.com")
    claimed_admin = create_access_token(
        user["user_id"], "sneaky@example.com", role="admin", token_version=0
    )
    assert c.get("/api/v1/admin/users", headers=_auth(claimed_admin)).status_code == 403


def test_admin_can_disable_user_and_disabled_user_is_locked_out(env):
    c = env["client"]
    admin = _register(c, "boss@example.com")["access_token"]
    victim = _register(c, "victim@example.com")
    vt = victim["access_token"]

    assert c.get("/api/v1/admin/users", headers=_auth(vt)).status_code == 403
    listing = c.get("/api/v1/admin/users", headers=_auth(admin)).json()
    assert listing["total"] == 2
    assert all("password_hash" not in u for u in listing["users"])

    res = c.patch(
        f"/api/v1/admin/users/{victim['user_id']}/status",
        headers=_auth(admin),
        json={"status": "disabled"},
    )
    assert res.status_code == 200 and res.json()["status"] == "disabled"
    assert c.get("/api/v1/sessions", headers=_auth(vt)).status_code == 401
    login = c.post("/api/v1/auth/login", json={"email": "victim@example.com", "password": PASSWORD})
    assert login.status_code == 401

    audit = c.get("/api/v1/admin/audit-log", headers=_auth(admin)).json()
    assert audit["entries"][0]["action"] == "user.status_change"
    assert audit["entries"][0]["detail"] == {"from": "active", "to": "disabled"}

    self_disable = c.patch(
        f"/api/v1/admin/users/{c.get('/api/v1/auth/me', headers=_auth(admin)).json()['user_id']}"
        "/status",
        headers=_auth(admin),
        json={"status": "disabled"},
    )
    assert self_disable.status_code == 400


def test_admin_endpoints_reject_beta_token_and_anonymous(env):
    c = env["client"]
    assert c.get("/api/v1/admin/users").status_code == 401
    assert (
        c.get("/api/v1/admin/users", headers={"X-Beta-Access-Key": "invite-2026"}).status_code
        == 403
    )


def test_login_rate_limited(env):
    c = env["client"]
    env["monkeypatch"].setenv("AUTH_RATE_LIMIT_ATTEMPTS", "3")
    _register(c, "rl@example.com")
    codes = [
        c.post(
            "/api/v1/auth/login", json={"email": "rl@example.com", "password": "bad-pass"}
        ).status_code
        for _ in range(4)
    ]
    assert codes == [401, 401, 401, 429]
    blocked = c.post("/api/v1/auth/login", json={"email": "rl@example.com", "password": PASSWORD})
    assert blocked.status_code == 429 and "Retry-After" in blocked.headers


def test_beta_token_no_longer_signs_user_tokens(env):
    """Without AUTH_SECRET in staging, user accounts are refused; beta key access still works."""
    c = env["client"]
    env["monkeypatch"].delenv("AUTH_SECRET")
    res = c.post("/api/v1/auth/register", json={"email": "z@example.com", "password": PASSWORD})
    assert res.status_code == 503
    forged_with_invite = create_access_token("usr_x", "z@example.com")
    assert c.get("/api/v1/sessions", headers=_auth(forged_with_invite)).status_code == 401
    assert (
        c.get("/api/v1/sessions", headers={"X-Beta-Access-Key": "invite-2026"}).status_code == 200
    )
    assert c.get("/api/v1/auth/status").json()["registration_enabled"] is False


def test_websocket_first_message_auth(env):
    c = env["client"]
    tok = _register(c, "ws@example.com")["access_token"]
    origin = {"Origin": "https://app.example.com"}

    with c.websocket_connect("/api/v1/ws/practice?auth=message", headers=origin) as ws:
        ws.send_json({"type": "auth", "token": tok})
        assert ws.receive_json()["type"] == "auth_ok"
        assert ws.receive_json()["type"] == "stream_ready"

    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/api/v1/ws/practice?auth=message", headers=origin) as ws:
            ws.send_json({"type": "auth", "token": "not-a-token"})
            ws.receive_json()

    c.post("/api/v1/auth/logout", headers=_auth(tok))
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/api/v1/ws/practice?auth=message", headers=origin) as ws:
            ws.send_json({"type": "auth", "token": tok})
            ws.receive_json()
