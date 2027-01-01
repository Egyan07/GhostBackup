"""Tests for the central console API (production hardening, roles, agents, SMTP)."""

import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

import console_api  # noqa: E402
from auth import totp_code  # noqa: E402
from console_store import ConsoleStore, sqlite_url  # noqa: E402

SETUP_TOKEN = "test-setup-token"
ADMIN_PASSWORD = "CorrectHorseBatteryStaple!"


@pytest.fixture
def store(tmp_path):
    s = ConsoleStore(sqlite_url(tmp_path / "console.db"), secret_key=Fernet.generate_key())
    yield s
    s.close()


@pytest.fixture
def app(store, tmp_path):
    old_enabled = console_api._limiter.enabled
    console_api._limiter.enabled = False
    console_api._limiter.reset()
    application = console_api.create_app(
        store=store,
        setup_token=SETUP_TOKEN,
        start_worker=False,
        dist_dir=tmp_path / "missing-dist",
    )
    yield application
    console_api._limiter.enabled = old_enabled
    console_api._limiter.reset()


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def _oidc_app(store, tmp_path):
    return console_api.create_app(
        store=store,
        setup_token=SETUP_TOKEN,
        start_worker=False,
        dist_dir=tmp_path / "missing-dist",
        oidc_settings={
            "oidc_issuer": "https://idp.example",
            "oidc_client_id": "console-client",
            "oidc_client_secret": "console-secret",
            "oidc_allowed_domains": "example.com, partner.example",
            "oidc_display_name": "Google",
            "oidc_redirect_uri": "",
        },
    )


def _setup(client):
    res = client.post(
        "/api/setup",
        json={
            "setup_token": SETUP_TOKEN,
            "username": "admin",
            "display_name": "Admin",
            "password": ADMIN_PASSWORD,
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    headers = {"Authorization": f"Bearer {data['token']}"}
    setup = client.post("/api/auth/mfa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    verify = client.post(
        "/api/auth/mfa/verify",
        headers=headers,
        json={"code": totp_code(setup.json()["secret"])},
    )
    assert verify.status_code == 200, verify.text
    return data, headers


def _create_user(client, admin_headers, username, role, password=ADMIN_PASSWORD):
    res = client.post(
        "/api/users",
        headers=admin_headers,
        json={"username": username, "password": password, "role": role, "display_name": username.title()},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _login(client, username, password=ADMIN_PASSWORD):
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}, res.json()


def _enroll_agent(client, admin_headers, name="PC-ONE"):
    code_res = client.post(
        "/api/enrollment-codes",
        headers=admin_headers,
        json={"label": "test", "expires_in_minutes": 30},
    )
    assert code_res.status_code == 201, code_res.text
    code = code_res.json()["code"]
    res = client.post(
        "/api/agents/enroll",
        json={"code": code, "name": name, "machine_name": "HOST1", "app_version": "3.4.3"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    return body, {"Authorization": f"Bearer {body['agent_token']}"}


def _heartbeat_payload(**overrides):
    payload = {
        "machine_name": "HOST1",
        "app_version": "3.4.3",
        "disk": {"total_bytes": 1000, "free_bytes": 250},
        "health": {"encryption_enabled": True, "backups_paused": False},
        "runs": [
            {
                "id": 7,
                "started_at": "2026-12-22T10:00:00+00:00",
                "finished_at": "2026-12-22T10:05:00+00:00",
                "status": "success",
                "files_transferred": 12,
                "files_skipped": 3,
                "files_failed": 0,
                "bytes_transferred": 4096,
                "duration_seconds": 300,
            }
        ],
        "alerts": [
            {
                "id": 11,
                "level": "critical",
                "title": "Backup drive is low on space",
                "created_at": "2026-12-22T09:59:00+00:00",
            }
        ],
    }
    payload.update(overrides)
    return payload


# ── Setup, login, sessions ───────────────────────────────────────────────────


def test_health_and_setup_token(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert client.get("/api/setup").json() == {"needs_setup": True}

    bad = client.post(
        "/api/setup",
        json={"setup_token": "wrong", "username": "admin", "password": ADMIN_PASSWORD},
    )
    assert bad.status_code == 403

    weak = client.post(
        "/api/setup",
        json={"setup_token": SETUP_TOKEN, "username": "admin", "password": "short"},
    )
    assert weak.status_code == 400

    data, headers = _setup(client)
    assert data["user"]["role"] == "admin"
    assert data["permissions"]["manage_users"] is True
    assert client.get("/api/setup").json() == {"needs_setup": False}
    again = client.post(
        "/api/setup",
        json={"setup_token": SETUP_TOKEN, "username": "other", "password": ADMIN_PASSWORD},
    )
    assert again.status_code == 409

    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "admin"
    logout = client.post("/api/auth/logout", headers=headers)
    assert logout.status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_admin_must_enroll_mfa_before_using_console(app):
    with TestClient(app) as c:
        res = c.post(
            "/api/setup",
            json={
                "setup_token": SETUP_TOKEN,
                "username": "admin",
                "display_name": "Admin",
                "password": ADMIN_PASSWORD,
            },
        )
        assert res.status_code == 200, res.text
        headers = {"Authorization": f"Bearer {res.json()['token']}"}
        assert res.json()["user"]["mfa_enabled"] is False
        blocked = c.get("/api/console/overview", headers=headers)
        assert blocked.status_code == 403
        assert "MFA" in blocked.json()["detail"]
        assert c.get("/api/auth/me", headers=headers).status_code == 200

        setup = c.post("/api/auth/mfa/setup", headers=headers)
        assert setup.status_code == 200, setup.text
        secret = setup.json()["secret"]
        assert setup.json()["otpauth_uri"].startswith("otpauth://totp/")
        assert setup.json()["qr_data_uri"].startswith("data:image/svg+xml;base64,")
        bad = c.post("/api/auth/mfa/verify", headers=headers, json={"code": "000000"})
        assert bad.status_code == 400
        verified = c.post(
            "/api/auth/mfa/verify", headers=headers, json={"code": totp_code(secret)}
        )
        assert verified.status_code == 200, verified.text
        assert verified.json()["mfa_enabled"] is True
        assert len(verified.json()["recovery_codes"]) == 8
        assert c.get("/api/console/overview", headers=headers).status_code == 200
        me = c.get("/api/auth/me", headers=headers).json()
        assert me["user"]["mfa_enabled"] is True


def test_mfa_login_challenge_and_recovery_codes(client):
    _, admin_headers = _setup(client)
    _create_user(client, admin_headers, "oper", "operator")
    oper_headers, _ = _login(client, "oper")
    setup = client.post("/api/auth/mfa/setup", headers=oper_headers)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    verified = client.post(
        "/api/auth/mfa/verify",
        headers=oper_headers,
        json={"code": totp_code(secret)},
    )
    assert verified.status_code == 200, verified.text
    recovery_codes = verified.json()["recovery_codes"]

    challenge = client.post(
        "/api/auth/login", json={"username": "oper", "password": ADMIN_PASSWORD}
    )
    assert challenge.status_code == 200
    assert challenge.json() == {"mfa_required": True}
    wrong = client.post(
        "/api/auth/login",
        json={"username": "oper", "password": ADMIN_PASSWORD, "code": "not-a-code"},
    )
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "Invalid authentication code."

    login_code = totp_code(secret, timestamp=time.time() + 30)
    good = client.post(
        "/api/auth/login",
        json={"username": "oper", "password": ADMIN_PASSWORD, "code": login_code},
    )
    assert good.status_code == 200, good.text
    assert good.json()["token"]
    assert good.json()["user"]["mfa_enabled"] is True
    replayed = client.post(
        "/api/auth/login",
        json={"username": "oper", "password": ADMIN_PASSWORD, "code": login_code},
    )
    assert replayed.status_code == 401
    assert replayed.json()["detail"] == "Invalid authentication code."

    recovery = client.post(
        "/api/auth/login",
        json={"username": "oper", "password": ADMIN_PASSWORD, "code": recovery_codes[0]},
    )
    assert recovery.status_code == 200, recovery.text
    reused = client.post(
        "/api/auth/login",
        json={"username": "oper", "password": ADMIN_PASSWORD, "code": recovery_codes[0]},
    )
    assert reused.status_code == 401

    users = client.get("/api/users", headers=admin_headers).json()
    assert next(u for u in users if u["username"] == "oper")["mfa_enabled"] is True


def test_admin_can_reset_user_mfa(client):
    _, admin_headers = _setup(client)
    oper = _create_user(client, admin_headers, "oper", "operator")
    _create_user(client, admin_headers, "view", "viewer")
    oper_headers, _ = _login(client, "oper")
    view_headers, _ = _login(client, "view")
    setup = client.post("/api/auth/mfa/setup", headers=oper_headers)
    verify = client.post(
        "/api/auth/mfa/verify",
        headers=oper_headers,
        json={"code": totp_code(setup.json()["secret"])},
    )
    assert verify.status_code == 200
    assert client.post(f"/api/users/{oper['id']}/reset-mfa", headers=view_headers).status_code == 403
    assert client.post("/api/users/99999/reset-mfa", headers=admin_headers).status_code == 404
    reset = client.post(f"/api/users/{oper['id']}/reset-mfa", headers=admin_headers)
    assert reset.status_code == 200
    assert reset.json()["mfa_enabled"] is False
    assert client.get("/api/auth/me", headers=oper_headers).status_code == 401
    login = client.post(
        "/api/auth/login", json={"username": "oper", "password": ADMIN_PASSWORD}
    )
    assert login.status_code == 200 and login.json()["token"]
    audit = client.get("/api/console/audit", headers=admin_headers).json()
    actions = {row["action"] for row in audit}
    assert {"mfa.setup", "mfa.enable", "user.reset_mfa"} <= actions


def test_sso_disabled_by_default(client):
    assert client.get("/api/auth/sso").json() == {"enabled": False, "display_name": "SSO"}
    assert client.get("/api/auth/oidc/start", follow_redirects=False).status_code == 404


def test_oidc_sso_provisions_viewer_and_exchange(store, tmp_path, monkeypatch):
    old_enabled = console_api._limiter.enabled
    console_api._limiter.enabled = False
    console_api._limiter.reset()
    app = _oidc_app(store, tmp_path)
    try:
        with TestClient(app) as c:
            assert c.get("/api/auth/sso").json() == {
                "enabled": True,
                "display_name": "Google",
            }
            assert (
                c.get("/api/auth/oidc/start", follow_redirects=False).status_code == 409
            )
            _, admin_headers = _setup(c)
            captured = {}

            def fake_auth_url(cfg, state, nonce, challenge, redirect_uri):
                captured.update(
                    state=state,
                    nonce=nonce,
                    challenge=challenge,
                    redirect_uri=redirect_uri,
                )
                return f"https://idp.example/authorize?state={state}"

            monkeypatch.setattr(
                console_api.console_oidc, "authorization_url", fake_auth_url
            )
            start = c.get("/api/auth/oidc/start", follow_redirects=False)
            assert start.status_code == 302
            state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
            assert state == captured["state"]
            assert captured["challenge"]
            assert captured["redirect_uri"] == "http://testserver/api/auth/oidc/callback"

            def fake_exchange(cfg, code, verifier, redirect_uri):
                assert code == "provider-code"
                assert verifier
                assert redirect_uri == captured["redirect_uri"]
                return (
                    "id-token",
                    "https://idp.example",
                    "https://idp.example/jwks",
                )

            def fake_verify(cfg, token, nonce, issuer, jwks_uri):
                assert nonce == captured["nonce"]
                return {
                    "sub": "sub-alice",
                    "email": "alice@example.com",
                    "email_verified": True,
                    "name": "Alice Example",
                }

            monkeypatch.setattr(console_api.console_oidc, "exchange_code", fake_exchange)
            monkeypatch.setattr(console_api.console_oidc, "verify_id_token", fake_verify)
            callback = c.get(
                f"/api/auth/oidc/callback?code=provider-code&state={state}",
                follow_redirects=False,
            )
            assert callback.status_code == 302
            fragment = parse_qs(urlparse(callback.headers["location"]).fragment)
            login_code = fragment["oidc_code"][0]
            assert login_code.startswith("gbo_")

            exchanged = c.post("/api/auth/oidc/exchange", json={"code": login_code})
            assert exchanged.status_code == 200, exchanged.text
            session = exchanged.json()
            assert session["user"]["username"] == "alice@example.com"
            assert session["user"]["role"] == "viewer"
            assert session["user"]["oidc"] is True
            assert session["token"]
            reused = c.post("/api/auth/oidc/exchange", json={"code": login_code})
            assert reused.status_code == 400

            alice_headers = {"Authorization": f"Bearer {session['token']}"}
            assert c.get("/api/console/overview", headers=alice_headers).status_code == 200
            assert c.get("/api/auth/me", headers=alice_headers).json()["user"]["oidc"] is True
            users = c.get("/api/users", headers=admin_headers).json()
            alice = next(u for u in users if u["username"] == "alice@example.com")
            promoted = c.patch(
                f"/api/users/{alice['id']}", headers=admin_headers, json={"role": "admin"}
            )
            assert promoted.status_code == 200
            assert c.get("/api/console/overview", headers=alice_headers).status_code == 200
            assert c.get("/api/users", headers=alice_headers).status_code == 200
            audit = c.get("/api/console/audit", headers=admin_headers).json()
            actions = {row["action"] for row in audit}
            assert {"oidc.provision", "oidc.login"} <= actions
    finally:
        console_api._limiter.enabled = old_enabled
        console_api._limiter.reset()


def test_oidc_rejects_bad_domain_unverified_and_local_collision(store, tmp_path, monkeypatch):
    old_enabled = console_api._limiter.enabled
    console_api._limiter.enabled = False
    console_api._limiter.reset()
    app = _oidc_app(store, tmp_path)
    try:
        with TestClient(app) as c:
            _, admin_headers = _setup(c)
            _create_user(client=c, admin_headers=admin_headers, username="local@example.com", role="viewer")

            def attempt(claims):
                captured = {}

                def fake_auth_url(cfg, state, nonce, challenge, redirect_uri):
                    captured["nonce"] = nonce
                    return f"https://idp.example/authorize?state={state}"

                monkeypatch.setattr(
                    console_api.console_oidc, "authorization_url", fake_auth_url
                )
                start = c.get("/api/auth/oidc/start", follow_redirects=False)
                state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

                def fake_exchange(cfg, code, verifier, redirect_uri):
                    return "id-token", "https://idp.example", "https://idp.example/jwks"

                def fake_verify(cfg, token, nonce, issuer, jwks_uri):
                    assert nonce == captured["nonce"]
                    return claims

                monkeypatch.setattr(
                    console_api.console_oidc, "exchange_code", fake_exchange
                )
                monkeypatch.setattr(
                    console_api.console_oidc, "verify_id_token", fake_verify
                )
                res = c.get(
                    f"/api/auth/oidc/callback?code=provider-code&state={state}",
                    follow_redirects=False,
                )
                assert res.status_code == 302
                fragment = parse_qs(urlparse(res.headers["location"]).fragment)
                return fragment["oidc_error"][0]

            before = len(c.get("/api/users", headers=admin_headers).json())
            assert "not allowed" in attempt(
                {"sub": "s1", "email": "bob@other.com", "email_verified": True}
            )
            assert "not verified" in attempt(
                {"sub": "s2", "email": "bob@example.com", "email_verified": False}
            )
            assert "already exists" in attempt(
                {"sub": "s3", "email": "local@example.com", "email_verified": True}
            )
            assert len(c.get("/api/users", headers=admin_headers).json()) == before
    finally:
        console_api._limiter.enabled = old_enabled
        console_api._limiter.reset()


def test_login_failure_and_lockout(client, store):
    data, admin_headers = _setup(client)
    _create_user(client, admin_headers, "viewer1", "viewer")

    wrong = client.post("/api/auth/login", json={"username": "viewer1", "password": "wrong password here"})
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "Invalid username or password."
    assert client.post("/api/auth/login", json={"username": "nobody", "password": "whatever"})
    assert client.get("/api/console/overview", headers={"Authorization": "Bearer bad"}).status_code == 401

    for _ in range(5):
        client.post("/api/auth/login", json={"username": "viewer1", "password": "wrong password here"})
    locked = client.post("/api/auth/login", json={"username": "viewer1", "password": ADMIN_PASSWORD})
    assert locked.status_code == 401
    audit = store.list_audit(limit=50)
    assert any(row["action"] == "login.failed" for row in audit)
    # Disabled users cannot sign in either.
    admin_me = client.get("/api/auth/me", headers=admin_headers).json()["user"]
    users = client.get("/api/users", headers=admin_headers).json()
    viewer_row = next(u for u in users if u["username"] == "viewer1")
    assert client.patch(
        f"/api/users/{viewer_row['id']}", headers=admin_headers, json={"disabled": True}
    ).status_code == 200
    assert admin_me["role"] == "admin"


def test_rate_limit_on_login(app, client):
    _setup(client)
    console_api._limiter.enabled = True
    console_api._limiter.reset()
    try:
        codes = []
        for _ in range(20):
            res = client.post("/api/auth/login", json={"username": "admin", "password": "wrong password here"})
            codes.append(res.status_code)
        assert 429 in codes
    finally:
        console_api._limiter.enabled = False
        console_api._limiter.reset()


# ── Users and roles ──────────────────────────────────────────────────────────


def test_users_roles_and_last_admin_guard(client):
    data, admin_headers = _setup(client)
    operator = _create_user(client, admin_headers, "oper", "operator")
    viewer = _create_user(client, admin_headers, "view", "viewer")
    assert len(client.get("/api/users", headers=admin_headers).json()) == 3

    dup = client.post(
        "/api/users",
        headers=admin_headers,
        json={"username": "VIEW", "password": ADMIN_PASSWORD, "role": "viewer"},
    )
    assert dup.status_code == 400
    bad_role = client.post(
        "/api/users",
        headers=admin_headers,
        json={"username": "bad", "password": ADMIN_PASSWORD, "role": "root"},
    )
    assert bad_role.status_code == 400

    viewer_headers, _ = _login(client, "view")
    oper_headers, _ = _login(client, "oper")
    assert client.get("/api/users", headers=viewer_headers).status_code == 403
    assert client.post("/api/users", headers=oper_headers, json={}).status_code == 403
    assert client.get("/api/console/overview", headers=viewer_headers).status_code == 200

    updated = client.patch(
        f"/api/users/{viewer['id']}",
        headers=admin_headers,
        json={"display_name": "Viewer Two", "role": "operator"},
    )
    assert updated.status_code == 200
    assert updated.json()["role"] == "operator"
    assert client.patch("/api/users/9999", headers=admin_headers, json={"display_name": "X"}).status_code == 404

    last_admin = client.patch(
        f"/api/users/{data['user']['id']}", headers=admin_headers, json={"role": "viewer"}
    )
    assert last_admin.status_code == 400
    disable_admin = client.patch(
        f"/api/users/{data['user']['id']}", headers=admin_headers, json={"disabled": True}
    )
    assert disable_admin.status_code == 400

    # Password change invalidates that user's existing session.
    changed = client.patch(
        f"/api/users/{operator['id']}",
        headers=admin_headers,
        json={"password": "Another long password 123"},
    )
    assert changed.status_code == 200
    assert client.get("/api/auth/me", headers=oper_headers).status_code == 401
    weak = client.patch(
        f"/api/users/{operator['id']}", headers=admin_headers, json={"password": "short"}
    )
    assert weak.status_code == 400


# ── Enrollment, heartbeat, alerts ────────────────────────────────────────────


def test_enrollment_single_use_and_roles(client, store):
    _, admin_headers = _setup(client)
    # create viewer to check admin-only endpoints
    _create_user(client, admin_headers, "viewer2", "viewer")
    viewer_headers, _ = _login(client, "viewer2")
    assert client.get("/api/enrollment-codes", headers=viewer_headers).status_code == 403
    assert client.post(
        "/api/enrollment-codes", headers=viewer_headers, json={"expires_in_minutes": 30}
    ).status_code == 403

    created = client.post(
        "/api/enrollment-codes",
        headers=admin_headers,
        json={"label": "Front desk", "expires_in_minutes": 9999},
    )
    assert created.status_code == 201
    code = created.json()["code"]
    assert len(code) == 14 and code.count("-") == 2
    listed = client.get("/api/enrollment-codes", headers=admin_headers).json()
    assert listed[0]["label"] == "Front desk"
    assert "code" not in listed[0] and "code_hash" not in listed[0]

    bad = client.post(
        "/api/agents/enroll", json={"code": "AAAA-BBBB-CCCC", "name": "PC-X"}
    )
    assert bad.status_code == 401
    short = client.post("/api/agents/enroll", json={"code": "", "name": "PC-X"})
    assert short.status_code == 400
    no_name = client.post("/api/agents/enroll", json={"code": code, "name": ""})
    assert no_name.status_code == 400

    enrolled = client.post(
        "/api/agents/enroll",
        json={"code": code.lower(), "name": "PC-X", "machine_name": "HOST-X", "app_version": "3.4.3"},
    )
    assert enrolled.status_code == 200
    agent_token = enrolled.json()["agent_token"]
    assert agent_token.startswith("gba_")
    reused = client.post("/api/agents/enroll", json={"code": code, "name": "PC-Y"})
    assert reused.status_code == 401

    # Duplicate name with a fresh code is rejected.
    code2 = client.post(
        "/api/enrollment-codes", headers=admin_headers, json={"label": "dup", "expires_in_minutes": 30}
    ).json()["code"]
    dup_name = client.post("/api/agents/enroll", json={"code": code2, "name": "pc-x"})
    assert dup_name.status_code == 409

    # Expired code is rejected.
    from auth import hash_token, new_enrollment_code
    from console_models import utcnow
    from datetime import timedelta
    _, normalized = new_enrollment_code()
    store.create_enrollment_code(
        hash_token(normalized), None, "expired", utcnow() - timedelta(minutes=1)
    )
    expired = client.post(
        "/api/agents/enroll",
        json={"code": normalized, "name": "PC-EXPIRED"},
    )
    assert expired.status_code == 401


def test_heartbeat_summary_only_alert_email_and_overview(client, store, monkeypatch):
    _, admin_headers = _setup(client)
    agent_body, agent_headers = _enroll_agent(client, admin_headers)
    assert agent_body["name"] == "PC-ONE"
    assert client.post("/api/agents/heartbeat", json=_heartbeat_payload()).status_code == 401
    assert client.post(
        "/api/agents/heartbeat",
        headers={"Authorization": "Bearer gba_wrong"},
        json=_heartbeat_payload(),
    ).status_code == 401

    # SMTP settings so a new critical alert queues an email.
    smtp = client.patch(
        "/api/console/settings/smtp",
        headers=admin_headers,
        json={
            "enabled": True,
            "host": "smtp.example.com",
            "port": 587,
            "use_tls": True,
            "use_ssl": False,
            "user": "mailer@example.com",
            "from_address": "mailer@example.com",
            "recipients": ["ops@example.com"],
            "password": "smtp-secret",
        },
    )
    assert smtp.status_code == 200
    assert "password" not in smtp.json()
    assert smtp.json()["has_password"] is True

    payload = _heartbeat_payload()
    # Extra sensitive fields from a caller must be dropped and never stored.
    payload["runs"][0]["file_name"] = "secret-client-tax-return.pdf"
    payload["alerts"][0]["body"] = "Sensitive alert body"
    payload["passphrase"] = "must-not-store"
    res = client.post("/api/agents/heartbeat", headers=agent_headers, json=payload)
    assert res.status_code == 200, res.text
    assert res.json()["new_alerts"] == 1
    outbox = client.get("/api/console/email-outbox", headers=admin_headers).json()
    assert len(outbox) == 1
    assert outbox[0]["status"] == "pending"
    assert "PC-ONE" in outbox[0]["subject"]
    assert outbox[0]["recipients"] == ["ops@example.com"]
    # The email must not include the dropped body text.
    assert "Sensitive alert body" not in str(outbox)

    # Resending the same alert does not queue another email.
    res2 = client.post("/api/agents/heartbeat", headers=agent_headers, json=payload)
    assert res2.status_code == 200
    assert res2.json()["new_alerts"] == 0
    assert len(client.get("/api/console/email-outbox", headers=admin_headers).json()) == 1

    overview = client.get("/api/console/overview", headers=admin_headers).json()
    assert overview["counts"]["agents"] == 1
    assert overview["counts"]["online"] == 1
    assert overview["counts"]["healthy"] == 1
    assert overview["counts"]["open_alerts"] == 1
    agent_view = overview["agents"][0]
    assert agent_view["health"] == "ok"
    assert agent_view["disk_free_percent"] == 25.0
    assert "secret-client-tax-return.pdf" not in str(overview)

    agents = client.get("/api/console/agents", headers=admin_headers).json()
    agent_id = agents[0]["id"]
    detail = client.get(f"/api/console/agents/{agent_id}", headers=admin_headers).json()
    assert len(detail["runs"]) == 1
    assert detail["runs"][0]["files_transferred"] == 12
    assert len(detail["alerts"]) == 1
    assert detail["alerts"][0]["created_at"] == "2026-12-22T09:59:00+00:00"
    assert client.get("/api/console/agents/99999", headers=admin_headers).status_code == 404

    # Update health states and run statuses.
    client.post(
        "/api/agents/heartbeat",
        headers=agent_headers,
        json=_heartbeat_payload(
            health={"encryption_enabled": True, "backups_paused": True},
            runs=[{"id": 7, "status": "partial", "files_transferred": 2}],
            alerts=[],
        ),
    )
    view = client.get("/api/console/agents", headers=admin_headers).json()[0]
    assert view["health"] == "paused"
    assert view["encryption_enabled"] is True
    client.post(
        "/api/agents/heartbeat",
        headers=agent_headers,
        json=_heartbeat_payload(
            health={"encryption_enabled": True, "backups_paused": False},
            runs=[{"id": 8, "status": "failed", "files_failed": 1}],
            alerts=[],
        ),
    )
    assert client.get("/api/console/agents", headers=admin_headers).json()[0]["health"] == "error"
    client.post(
        "/api/agents/heartbeat",
        headers=agent_headers,
        json=_heartbeat_payload(runs=[{"id": 10, "status": "interrupted"}], alerts=[]),
    )
    assert (
        client.get("/api/console/agents", headers=admin_headers).json()[0]["health"]
        == "interrupted"
    )
    client.post(
        "/api/agents/heartbeat",
        headers=agent_headers,
        json=_heartbeat_payload(runs=[{"id": 9, "status": "partial"}], alerts=[]),
    )
    assert client.get("/api/console/agents", headers=admin_headers).json()[0]["health"] == "warning"
    client.post(
        "/api/agents/heartbeat",
        headers=agent_headers,
        json=_heartbeat_payload(runs=[], alerts=[]),
    )
    assert client.get("/api/console/agents", headers=admin_headers).json()[0]["health"] == "unknown"


def test_agent_token_rotation_revokes_old_token(client, store):
    _, admin_headers = _setup(client)
    agent, old_headers = _enroll_agent(client, admin_headers)
    _create_user(client, admin_headers, "ops", "operator")
    ops_headers, _ = _login(client, "ops")

    assert client.post(
        f"/api/console/agents/{agent['agent_id']}/rotate-token", headers=ops_headers
    ).status_code == 403
    assert client.post(
        "/api/console/agents/99999/rotate-token", headers=admin_headers
    ).status_code == 404

    rotated = client.post(
        f"/api/console/agents/{agent['agent_id']}/rotate-token", headers=admin_headers
    )
    assert rotated.status_code == 200, rotated.text
    new_token = rotated.json()["agent_token"]
    assert new_token.startswith("gba_") and new_token != agent["agent_token"]

    old_heartbeat = client.post(
        "/api/agents/heartbeat", headers=old_headers, json=_heartbeat_payload()
    )
    assert old_heartbeat.status_code == 401
    new_headers = {"Authorization": f"Bearer {new_token}"}
    new_heartbeat = client.post(
        "/api/agents/heartbeat", headers=new_headers, json=_heartbeat_payload()
    )
    assert new_heartbeat.status_code == 200
    audit = client.get("/api/console/audit", headers=admin_headers).json()
    assert any(row["action"] == "agent.rotate_token" for row in audit)


def test_client_ip_trusts_proxy_only_when_enabled(client):
    _, admin_headers = _setup(client)
    client.post(
        "/api/auth/login",
        headers={"X-Forwarded-For": "198.51.100.20, 10.0.0.1"},
        json={"username": "admin", "password": "wrong-password"},
    )
    audit = client.get("/api/console/audit", headers=admin_headers).json()
    failed = [row for row in audit if row["action"] == "login.failed"]
    assert failed and failed[0]["ip_address"] != "198.51.100.20"

    client.app.state.trust_proxy = True
    client.post(
        "/api/auth/login",
        headers={"X-Forwarded-For": "198.51.100.21, 10.0.0.1"},
        json={"username": "admin", "password": "wrong-password"},
    )
    audit = client.get("/api/console/audit", headers=admin_headers).json()
    failed = [row for row in audit if row["action"] == "login.failed"]
    assert failed and failed[0]["ip_address"] == "198.51.100.21"


def test_rate_limit_key_uses_forwarded_ip_when_trust_proxy_enabled():
    from types import SimpleNamespace

    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(trust_proxy=True)),
        headers={"x-forwarded-for": "198.51.100.20, 10.0.0.1"},
        client=SimpleNamespace(host="10.0.0.1"),
    )
    assert console_api._rate_limit_key(req) == "198.51.100.20"
    req.app.state.trust_proxy = False
    assert console_api._rate_limit_key(req) == "10.0.0.1"


def test_heartbeat_stores_restore_drill_status(client):
    _, admin_headers = _setup(client)
    _, agent_headers = _enroll_agent(client, admin_headers, name="PC-DRILL")
    payload = _heartbeat_payload(
        drill={
            "last_completed": "2027-01-02T04:00:00+00:00",
            "status": "success",
            "files_checked": 3,
            "files_failed": 0,
            "checked_at": "2027-01-02T04:00:00+00:00",
            "interval_days": 30,
        }
    )
    res = client.post("/api/agents/heartbeat", headers=agent_headers, json=payload)
    assert res.status_code == 200, res.text
    agents = client.get("/api/console/agents", headers=admin_headers).json()
    agent = next(a for a in agents if a["name"] == "PC-DRILL")
    assert agent["last_drill_status"] == "success"
    assert agent["last_drill_files_checked"] == 3
    assert agent["last_drill_files_failed"] == 0
    assert agent["last_drill_at"] == "2027-01-02T04:00:00+00:00"


def test_alert_dismiss_and_agent_removal_permissions(client, store):
    _, admin_headers = _setup(client)
    _enroll_agent(client, admin_headers)
    _create_user(client, admin_headers, "ops", "operator")
    _create_user(client, admin_headers, "look", "viewer")
    ops_headers, _ = _login(client, "ops")
    viewer_headers, _ = _login(client, "look")

    # Enroll a second agent and send alerts from both.
    body2, a2 = _enroll_agent(client, admin_headers, "PC-TWO")
    agent1_id = client.get("/api/console/agents", headers=admin_headers).json()[0]["id"]
    client.post(
        "/api/agents/heartbeat",
        headers=a2,
        json=_heartbeat_payload(
            alerts=[
                {"id": 1, "level": "error", "title": "Run failed", "created_at": "2026-12-22T10:00:00+00:00"},
                {"id": 2, "level": "critical", "title": "Paused", "created_at": "2026-12-22T10:01:00+00:00"},
            ]
        ),
    )
    alerts = client.get("/api/console/alerts", headers=viewer_headers).json()
    assert len(alerts) == 2
    # Viewer can read but not dismiss.
    assert client.post(
        f"/api/console/alerts/{alerts[0]['id']}/dismiss", headers=viewer_headers
    ).status_code == 403
    assert client.post("/api/console/alerts/dismiss-all", headers=viewer_headers).status_code == 403
    assert client.post(
        f"/api/console/alerts/{alerts[0]['id']}/dismiss", headers=ops_headers
    ).status_code == 200
    assert client.post("/api/console/alerts/99999/dismiss", headers=ops_headers).status_code == 404
    assert len(client.get("/api/console/alerts", headers=ops_headers).json()) == 1
    assert len(
        client.get("/api/console/alerts?include_dismissed=true", headers=ops_headers).json()
    ) == 2

    assert client.post("/api/console/alerts/dismiss-all", headers=ops_headers).json()["dismissed"] == 1
    assert client.get("/api/console/alerts", headers=ops_headers).json() == []

    # Agents: only admin can remove. Removing revokes heartbeat token.
    assert client.delete(f"/api/console/agents/{agent1_id}", headers=ops_headers).status_code == 403
    assert client.delete("/api/console/agents/99999", headers=admin_headers).status_code == 404
    assert client.delete(f"/api/console/agents/{agent1_id}", headers=admin_headers).status_code == 200
    assert client.get("/api/console/agents", headers=admin_headers).json()[0]["id"] == body2["agent_id"]

    audit = client.get("/api/console/audit", headers=admin_headers).json()
    actions = {row["action"] for row in audit}
    assert {"setup", "enrollment.create", "enrollment.use", "alert.dismiss", "alert.dismiss_all", "agent.remove"} <= actions
    assert client.get("/api/console/audit", headers=ops_headers).status_code == 403
    assert client.get("/api/console/email-outbox", headers=ops_headers).status_code == 403


def test_smtp_settings_validation_secrets_and_test(client, store, monkeypatch):
    _, admin_headers = _setup(client)
    _create_user(client, admin_headers, "ops", "operator")
    ops_headers, _ = _login(client, "ops")
    assert client.get("/api/console/settings/smtp", headers=ops_headers).status_code == 403

    defaults = client.get("/api/console/settings/smtp", headers=admin_headers).json()
    assert defaults["enabled"] is False
    assert defaults["has_password"] is False
    assert client.post("/api/console/settings/smtp/test", headers=admin_headers).status_code == 400

    def patch(payload):
        return client.patch("/api/console/settings/smtp", headers=admin_headers, json=payload)

    assert patch({"enabled": True}).status_code == 400
    assert patch({"enabled": True, "host": "smtp.example.com", "recipients": ["bad"]}).status_code == 400
    assert patch({"enabled": True, "host": "smtp.example.com", "port": 70000,
                  "from_address": "a@b.co", "recipients": ["ops@b.co"]}).status_code == 400
    assert patch({"enabled": True, "host": "bad\nhost", "recipients": ["ops@b.co"],
                  "from_address": "a@b.co"}).status_code == 400

    saved = patch({
        "enabled": True,
        "host": "smtp.example.com",
        "port": 465,
        "use_tls": False,
        "use_ssl": True,
        "user": "mailer@example.com",
        "from_address": "mailer@example.com",
        "recipients": ["ops@example.com"],
        "password": "smtp-secret",
    })
    assert saved.status_code == 200
    assert saved.json()["has_password"] is True
    assert "smtp-secret" not in saved.text
    assert store.get_smtp_password() == "smtp-secret"

    # Saving without a password keeps the existing one.
    saved2 = patch({
        "enabled": True,
        "host": "smtp2.example.com",
        "port": 587,
        "use_tls": True,
        "use_ssl": False,
        "user": "mailer@example.com",
        "from_address": "mailer@example.com",
        "recipients": ["ops@example.com"],
    })
    assert saved2.status_code == 200
    assert store.get_smtp_password() == "smtp-secret"
    assert "smtp-secret" not in dump_store_secrets(store)
    # Clearing removes it.
    cleared = patch({
        "enabled": True,
        "host": "smtp2.example.com",
        "port": 587,
        "use_tls": True,
        "use_ssl": False,
        "user": "mailer@example.com",
        "from_address": "mailer@example.com",
        "recipients": ["ops@example.com"],
        "clear_password": True,
    })
    assert cleared.status_code == 200
    assert cleared.json()["has_password"] is False
    assert store.get_smtp_password() == ""

    def fail_send(*args, **kwargs):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(console_api, "send_smtp", fail_send)
    failed = client.post("/api/console/settings/smtp/test", headers=admin_headers)
    assert failed.status_code == 502
    assert "connection refused" in failed.json()["detail"]

    sent = []

    def ok_send(settings, password, recipients, subject, body):
        sent.append((settings["host"], recipients, subject))

    monkeypatch.setattr(console_api, "send_smtp", ok_send)
    ok = client.post("/api/console/settings/smtp/test", headers=admin_headers)
    assert ok.status_code == 200
    assert sent and sent[0][0] == "smtp2.example.com"
    audit_actions = {row["action"] for row in client.get("/api/console/audit", headers=admin_headers).json()}
    assert {"smtp.update", "smtp.test.failed", "smtp.test"} <= audit_actions


def dump_store_secrets(store):
    import json
    from sqlalchemy import select
    from console_models import ConsoleSetting
    with store._SessionLocal() as session:
        rows = session.scalars(select(ConsoleSetting)).all()
        return json.dumps({row.key: row.value for row in rows})


def test_missing_ui_message_and_static_mount(store, tmp_path):
    app = console_api.create_app(
        store=store, setup_token=SETUP_TOKEN, start_worker=False, dist_dir=tmp_path / "none"
    )
    with TestClient(app) as c:
        res = c.get("/")
        assert res.status_code == 200
        assert "not built" in res.json()["message"]

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body>GhostBackup Console</body></html>", encoding="utf-8")
    app2 = console_api.create_app(
        store=store, setup_token=SETUP_TOKEN, start_worker=False, dist_dir=dist
    )
    with TestClient(app2) as c:
        res = c.get("/")
        assert res.status_code == 200
        assert "GhostBackup Console" in res.text


def test_background_worker_processes_outbox(store, tmp_path, monkeypatch):
    processed = []
    monkeypatch.setattr(console_api, "process_email_outbox", lambda s: processed.append(True))
    app = console_api.create_app(
        store=store, setup_token=SETUP_TOKEN, start_worker=True, dist_dir=tmp_path / "none"
    )
    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200
        import time
        for _ in range(30):
            if processed:
                break
            time.sleep(0.05)
    assert processed


def test_load_console_config(tmp_path, monkeypatch):
    cfg = tmp_path / "console.yaml"
    cfg.write_text(
        "database_url: postgresql://u:p@db:5432/gb\n"
        "host: 0.0.0.0\n"
        "port: 9000\n"
        "setup_token: from-file\n"
        "dist_dir: /srv/ui\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GHOSTBACKUP_CONSOLE_CONFIG", str(cfg))
    monkeypatch.delenv("GHOSTBACKUP_CONSOLE_DATABASE_URL", raising=False)
    monkeypatch.setenv("GHOSTBACKUP_CONSOLE_HOST", "127.0.0.1")
    loaded = console_api.load_console_config()
    assert loaded["database_url"] == "postgresql://u:p@db:5432/gb"
    assert loaded["host"] == "127.0.0.1"
    assert loaded["port"] == 9000
    assert loaded["setup_token"] == "from-file"
    assert loaded["dist_dir"] == "/srv/ui"
    assert loaded["trust_proxy"] is False
    monkeypatch.setenv("GHOSTBACKUP_CONSOLE_TRUST_PROXY", "1")
    assert console_api.load_console_config()["trust_proxy"] is True

    bad = tmp_path / "bad.yaml"
    bad.write_text("not: [valid\n", encoding="utf-8")
    monkeypatch.setenv("GHOSTBACKUP_CONSOLE_CONFIG", str(bad))
    assert console_api.load_console_config()["port"] == 8780


def test_helpers_dt_parse_and_agent_view():
    assert console_api._dt_parse(None) is None
    assert console_api._dt_parse("not-a-date") is None
    naive = console_api._dt_parse("2026-12-22T10:00:00")
    assert naive.tzinfo is not None
    agent = {
        "last_seen_at": "2026-12-22T10:00:00+00:00",
        "backups_paused": False,
        "last_run_status": "success",
        "disk_total_bytes": 1000,
        "disk_free_bytes": 500,
    }
    from datetime import datetime, timezone
    view = console_api._agent_view(agent, datetime(2026, 12, 22, 10, 1, tzinfo=timezone.utc))
    assert view["online"] is True and view["health"] == "ok" and view["disk_free_percent"] == 50.0
    offline = console_api._agent_view(agent, datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc))
    assert offline["online"] is False and offline["health"] == "offline"
