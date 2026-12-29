"""Tests for the console store, migrations, auth helpers, email outbox and agent."""

import smtplib
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).parent.parent))

import auth  # noqa: E402
import console_agent  # noqa: E402
import console_mail  # noqa: E402
from auth import (  # noqa: E402
    generate_totp_secret,
    hash_password,
    hash_token,
    new_enrollment_code,
    new_recovery_codes,
    new_token,
    normalize_enrollment_code,
    normalize_recovery_code,
    role_at_least,
    totp_code,
    totp_matching_counter,
    totp_provisioning_uri,
    validate_password,
    validate_role,
    verify_password,
    verify_totp,
)
from console_models import ConsoleSetting, utcnow  # noqa: E402
from console_store import (  # noqa: E402
    ConsoleStore,
    normalize_database_url,
    sqlite_url,
)

KEY = Fernet.generate_key()


@pytest.fixture
def store(tmp_path):
    s = ConsoleStore(sqlite_url(tmp_path / "console.db"), secret_key=KEY)
    yield s
    s.close()


def _admin(store):
    return store.create_user("admin", "Admin", "CorrectHorseBatteryStaple!", "admin")


# ── auth helpers ─────────────────────────────────────────────────────────────


def test_auth_helpers():
    hashed = hash_password("CorrectHorseBatteryStaple!")
    assert hashed.startswith("scrypt$")
    assert verify_password("CorrectHorseBatteryStaple!", hashed)
    assert not verify_password("wrong password", hashed)
    assert not verify_password("CorrectHorseBatteryStaple!", "garbage")

    with pytest.raises(ValueError):
        validate_password("short")
    with pytest.raises(ValueError):
        validate_password(123)  # type: ignore[arg-type]
    validate_password("long enough password")
    validate_role("admin")
    with pytest.raises(ValueError):
        validate_role("root")
    assert role_at_least("admin", "operator")
    assert role_at_least("operator", "operator")
    assert not role_at_least("viewer", "operator")
    assert not role_at_least("unknown", "viewer")

    token = new_token("gba_")
    assert token.startswith("gba_") and len(token) > 20
    assert len(hash_token(token)) == 64
    assert new_token("x_") != new_token("x_")

    formatted, normalized = new_enrollment_code()
    assert len(formatted) == 14 and formatted.count("-") == 2
    assert normalize_enrollment_code(formatted.lower()) == normalized
    assert normalize_enrollment_code("") == ""
    assert normalize_enrollment_code("bad code!") == "BADCODE"

    secret = generate_totp_secret()
    code = totp_code(secret, timestamp=1_700_000_000)
    assert len(code) == 6 and code.isdigit()
    assert verify_totp(secret, code, timestamp=1_700_000_000)
    assert verify_totp(secret, code, timestamp=1_700_000_030)
    assert not verify_totp(secret, code, timestamp=1_700_000_090)
    assert not verify_totp(secret, "bad", timestamp=1_700_000_000)
    assert totp_matching_counter(secret, code, timestamp=1_700_000_000) == 1_700_000_000 // 30
    assert totp_matching_counter(secret, code, timestamp=1_700_000_030) == 1_700_000_000 // 30
    assert totp_matching_counter(secret, code, timestamp=1_700_000_090) is None
    assert totp_provisioning_uri(secret, "admin").startswith("otpauth://totp/")
    recovery = new_recovery_codes()
    assert len(recovery) == 8
    assert normalize_recovery_code(recovery[0].lower()) == recovery[0].replace("-", "")


# ── store setup and migrations ───────────────────────────────────────────────


def test_database_url_normalization(tmp_path):
    assert normalize_database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("sqlite:///x.db") == "sqlite:///x.db"
    assert sqlite_url(tmp_path / "a.db").startswith("sqlite:///")


def test_sqlite_store_creates_key_and_migrations_are_idempotent(tmp_path):
    db = tmp_path / "console.db"
    s = ConsoleStore(sqlite_url(db), migrate=True)
    assert s.count_users() == 0
    s.close()
    key_file = db.with_suffix(".key")
    assert key_file.exists()
    assert db.exists()
    s2 = ConsoleStore(sqlite_url(db), migrate=True, secret_key=None)
    assert s2.count_users() == 0
    s2.close()


def test_postgres_requires_secret_key(monkeypatch):
    monkeypatch.delenv("GHOSTBACKUP_CONSOLE_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY is required"):
        ConsoleStore("postgresql://u:p@127.0.0.1:1/db", migrate=False, secret_key=None)
    with pytest.raises(Exception):
        ConsoleStore("postgresql://u:p@127.0.0.1:1/db", migrate=False, secret_key=b"bad")
    monkeypatch.setenv("GHOSTBACKUP_CONSOLE_SECRET_KEY", KEY.decode())
    s = ConsoleStore("postgresql://u:p@127.0.0.1:1/db", migrate=False)
    s.close()


# ── users, sessions, lockout ─────────────────────────────────────────────────


def test_users_and_last_admin_guard(store):
    admin = _admin(store)
    assert store.get_user(admin["id"])["username"] == "admin"
    assert store.get_user(99999) is None
    assert store.get_user_by_username("ADMIN")["id"] == admin["id"]
    assert store.get_user_by_username("missing") is None

    for bad in ("bad name", "", "x" * 81):
        with pytest.raises(ValueError):
            store.create_user(bad, "", "CorrectHorseBatteryStaple!", "viewer")
    with pytest.raises(ValueError):
        store.create_user("someone", "", "CorrectHorseBatteryStaple!", "root")
    with pytest.raises(ValueError):
        store.create_user("ADMIN", "", "CorrectHorseBatteryStaple!", "viewer")
    with pytest.raises(ValueError):
        store.update_user(admin["id"], role="viewer")
    with pytest.raises(ValueError):
        store.update_user(admin["id"], disabled=True)
    with pytest.raises(ValueError):
        store.update_user(admin["id"], role="root")
    assert store.update_user(99999, display_name="x") is None

    user = store.create_user("viewer", "", "CorrectHorseBatteryStaple!", "viewer")
    assert user["display_name"] == "viewer"
    assert len(store.list_users()) == 2
    updated = store.update_user(
        user["id"], display_name="New Name", role="operator", password="Another long password 1"
    )
    assert updated["display_name"] == "New Name"
    assert updated["role"] == "operator"
    assert store.authenticate("viewer", "Another long password 1")["user"]["id"] == user["id"]

    # Multiple admins allow demoting one.
    second = store.create_user("admin2", "Admin 2", "CorrectHorseBatteryStaple!", "admin")
    assert store.active_admin_count() == 2
    assert store.active_admin_count(exclude_user_id=admin["id"]) == 1
    assert store.update_user(second["id"], role="viewer")["role"] == "viewer"


def test_mfa_enrollment_recovery_and_login(store, monkeypatch):
    now = 1_700_000_000
    monkeypatch.setattr(auth.time, "time", lambda: now)
    admin = _admin(store)
    assert admin["mfa_enabled"] is False
    assert store.authenticate("admin", "CorrectHorseBatteryStaple!")["reason"] == "ok"
    secret = store.start_mfa_setup(admin["id"])
    assert secret and store.get_user(admin["id"])["mfa_enabled"] is False
    assert store.verify_mfa_setup(admin["id"], "bad") is None
    setup_code = totp_code(secret, timestamp=now)
    codes = store.verify_mfa_setup(admin["id"], setup_code)
    assert codes and len(codes) == 8
    assert store.get_user(admin["id"])["mfa_enabled"] is True
    with pytest.raises(ValueError):
        store.start_mfa_setup(admin["id"])
    with pytest.raises(ValueError):
        store.verify_mfa_setup(admin["id"], totp_code(secret, timestamp=now))

    assert store.authenticate("admin", "CorrectHorseBatteryStaple!")["reason"] == "mfa_required"
    invalid = store.authenticate("admin", "CorrectHorseBatteryStaple!", "bad")
    assert invalid["reason"] == "mfa_invalid"
    replayed_setup = store.authenticate("admin", "CorrectHorseBatteryStaple!", setup_code)
    assert replayed_setup["reason"] == "mfa_invalid"
    now += 30
    login_code = totp_code(secret, timestamp=now)
    ok = store.authenticate("admin", "CorrectHorseBatteryStaple!", login_code)
    assert ok["user"]["id"] == admin["id"]
    replayed = store.authenticate("admin", "CorrectHorseBatteryStaple!", login_code)
    assert replayed["reason"] == "mfa_invalid"
    recovery = store.authenticate("admin", "CorrectHorseBatteryStaple!", codes[0])
    assert recovery["user"]["id"] == admin["id"]
    reused = store.authenticate("admin", "CorrectHorseBatteryStaple!", codes[0])
    assert reused["reason"] == "mfa_invalid"

    assert store.reset_mfa(admin["id"])["mfa_enabled"] is False
    assert store.reset_mfa(99999) is None
    assert store.authenticate("admin", "CorrectHorseBatteryStaple!")["reason"] == "ok"


def test_oidc_users_and_one_time_codes(store):
    user = store.create_oidc_user(
        "https://idp.example", "sub-1", "alice@example.com", "Alice"
    )
    assert user["oidc"] is True and user["role"] == "viewer"
    assert store.get_user_by_oidc("https://idp.example", "sub-1")["id"] == user["id"]
    assert store.get_user_by_oidc("https://idp.example", "missing") is None
    assert store.authenticate("alice@example.com", "CorrectHorseBatteryStaple!")["reason"] == "invalid"
    with pytest.raises(ValueError):
        store.start_mfa_setup(user["id"])
    with pytest.raises(ValueError):
        store.create_oidc_user("https://idp.example", "sub-2", "alice@example.com", "Alice 2")

    state_hash = "a" * 64
    store.create_oidc_state(
        state_hash, {"nonce": "n", "verifier": "v", "redirect_uri": "https://x/cb"}
    )
    state = store.consume_oidc_state(state_hash)
    assert state and state["nonce"] == "n" and state["verifier"] == "v"
    assert store.consume_oidc_state(state_hash) is None

    code_hash = "b" * 64
    store.create_oidc_login(code_hash, user["id"])
    assert store.consume_oidc_login(code_hash) == user["id"]
    assert store.consume_oidc_login(code_hash) is None


def test_authentication_lockout_disabled_and_sessions(store):
    admin = _admin(store)
    user = store.create_user("viewer", "Viewer", "CorrectHorseBatteryStaple!", "viewer")

    assert store.authenticate("missing", "x")["reason"] == "invalid"
    token = new_token("gbc_")
    expires = store.create_session(user["id"], hash_token(token))
    assert expires
    session_user = store.get_session_user(hash_token(token))
    assert session_user["username"] == "viewer"
    assert store.get_session_user("0" * 64) is None
    assert store.delete_session(hash_token(token)) is True
    assert store.delete_session(hash_token(token)) is False

    for _ in range(4):
        assert store.authenticate("viewer", "wrong password")["reason"] == "invalid"
    assert store.authenticate("viewer", "wrong password")["reason"] == "invalid"
    assert store.authenticate("viewer", "CorrectHorseBatteryStaple!")["reason"] == "locked"
    locked = store.authenticate("viewer", "CorrectHorseBatteryStaple!")
    assert locked["user"] is None

    # Unlock by password reset (admin) then disable.
    store.update_user(user["id"], password="Another long password 1")
    assert store.authenticate("viewer", "Another long password 1")["user"]["id"] == user["id"]
    token2 = new_token("gbc_")
    store.create_session(user["id"], hash_token(token2))
    store.update_user(user["id"], disabled=True)
    assert store.authenticate("viewer", "Another long password 1")["reason"] == "disabled"
    assert store.get_session_user(hash_token(token2)) is None
    assert store.active_admin_count() == 1

    # Expired sessions are rejected and cleaned up.
    t3 = new_token("gbc_")
    store.create_session(user["id"], hash_token(t3), hours=-1)
    assert store.get_session_user(hash_token(t3)) is None


# ── enrollment, agents, alerts ───────────────────────────────────────────────


def test_enrollment_and_agents(store):
    admin = _admin(store)
    assert store.list_enrollment_codes() == []
    formatted, normalized = new_enrollment_code()
    code = store.create_enrollment_code(
        hash_token(normalized), admin["id"], "Label", utcnow() + timedelta(minutes=10)
    )
    assert code["label"] == "Label"
    assert "code_hash" not in code and code["used_at"] is None
    listed = store.list_enrollment_codes()
    assert len(listed) == 1 and "code_hash" not in listed[0]

    token = new_token("gba_")
    agent = store.enroll_agent(
        hash_token("unknown"), "PC1", "H1", "3.4.3", hash_token(token)
    )
    assert agent is None
    agent = store.enroll_agent(
        hash_token(normalized), "PC1", "H1", "3.4.3", hash_token(token)
    )
    assert agent["name"] == "PC1" and agent["app_version"] == "3.4.3"
    # Code is single use.
    assert store.enroll_agent(
        hash_token(normalized), "PC2", "H2", "3.4.3", hash_token(new_token("gba_"))
    ) is None
    # Duplicate agent name is rejected.
    _, normalized2 = new_enrollment_code()
    store.create_enrollment_code(
        hash_token(normalized2), admin["id"], "2", utcnow() + timedelta(minutes=10)
    )
    with pytest.raises(ValueError):
        store.enroll_agent(hash_token(normalized2), "pc1", "H2", "3.4.3", hash_token(new_token("gba_")))
    # Expired code rejected.
    _, normalized3 = new_enrollment_code()
    store.create_enrollment_code(
        hash_token(normalized3), admin["id"], "3", utcnow() - timedelta(minutes=1)
    )
    assert store.enroll_agent(
        hash_token(normalized3), "PC3", "H3", "3.4.3", hash_token(new_token("gba_"))
    ) is None

    assert store.get_agent(agent["id"])["name"] == "PC1"
    assert store.get_agent_by_token_hash(hash_token(token))["id"] == agent["id"]
    assert store.get_agent_by_token_hash("0" * 64) is None
    assert len(store.list_agents()) == 1

    # Heartbeat ingest: runs upsert, alert dedupe, ignore invalid entries.
    payload = {
        "machine_name": "H1",
        "app_version": "3.4.3",
        "disk": {"total_bytes": 1000, "free_bytes": 100},
        "health": {"encryption_enabled": True, "backups_paused": False},
        "runs": [
            {"id": 5, "status": "success", "started_at": "t1", "files_transferred": 3},
            {"id": 5, "status": "failed"},
            {"id": None, "status": "x"},
            {"id": 6, "status": "partial", "started_at": "", "finished_at": ""},
            "bad",
        ],
        "alerts": [
            {"id": 9, "level": "error", "title": "First", "created_at": "c1"},
            {"id": 9, "level": "error", "title": "First"},
            {"id": None, "title": "bad"},
            {"id": 10, "level": "warning", "title": "Second", "body": "secret body"},
            "bad",
        ],
    }
    result = store.ingest_heartbeat(agent["id"], payload)
    assert result is not None and len(result["new_alerts"]) == 2
    assert store.ingest_heartbeat(99999, payload) is None
    updated = store.ingest_heartbeat(
        agent["id"],
        {
            "machine_name": "H1x",
            "health": {"encryption_enabled": False, "backups_paused": True},
            "runs": [{"id": 5, "status": "failed", "files_failed": 2}],
            "alerts": [{"id": 9, "level": "critical", "title": "First updated", "created_at": "c2"}],
        },
    )
    assert updated["new_alerts"] == []
    runs = store.get_agent_runs(agent["id"])
    assert len(runs) == 2
    run5 = next(r for r in runs if r["local_run_id"] == 5)
    assert run5["status"] == "failed" and run5["files_failed"] == 2
    alerts = store.get_agent_alerts(agent["id"])
    assert len(alerts) == 2
    alert9 = next(a for a in alerts if a["local_alert_id"] == 9)
    assert alert9["level"] == "critical" and alert9["title"] == "First updated"
    assert "body" not in alerts[0]

    assert store.dismiss_alert(alert9["id"], admin["id"]) is True
    assert store.dismiss_alert(alert9["id"], admin["id"]) is True
    assert store.dismiss_alert(99999) is False
    assert len(store.get_agent_alerts(agent["id"])) == 1
    assert len(store.list_alerts(include_dismissed=True)) == 2
    assert len(store.list_alerts()) == 1
    assert store.get_agent(agent["id"])["alert_count"] == 1
    assert store.remove_agent(agent["id"]) is True
    assert store.remove_agent(agent["id"]) is False
    assert store.get_agent_by_token_hash(hash_token(token)) is None


# ── settings, audit, outbox ──────────────────────────────────────────────────


def test_settings_encryption_and_audit(store):
    admin = _admin(store)
    assert store.get_setting("missing", "d") == "d"
    store.set_setting("key", {"a": 1})
    assert store.get_setting("key") == {"a": 1}
    store.set_secret("smtp_password", "super-secret")
    assert store.get_secret("smtp_password") == "super-secret"
    assert store.get_secret("missing") == ""
    with store._SessionLocal() as session:
        rows = session.scalars(select(ConsoleSetting).where(ConsoleSetting.key == "smtp_password")).all()
        assert "super-secret" not in rows[0].value
    store.set_secret("long_value", "x" * 5000)
    assert store.get_secret("long_value") == "x" * 5000

    defaults = store.get_smtp_settings()
    assert defaults["enabled"] is False and defaults["recipients"] == []
    store.save_smtp_settings(
        {"enabled": True, "host": "smtp.x", "port": 587, "recipients": ["a@b.co"]},
        password="pw",
    )
    assert store.get_smtp_settings()["has_password"] is True
    assert store.get_smtp_password() == "pw"
    store.save_smtp_settings({"enabled": False, "host": "smtp.x"}, password=None)
    assert store.get_smtp_password() == "pw"
    store.save_smtp_settings({"enabled": False, "host": "smtp.x"}, clear_password=True)
    assert store.get_smtp_password() == ""

    store.add_audit(admin, "action", target="t", detail={"x": 1}, ip_address="1.2.3.4")
    store.add_audit(None, "anon", detail="text")
    audit = store.list_audit()
    assert len(audit) == 2
    assert audit[0]["actor_name"] == "" and audit[0]["detail"] == "text"
    assert audit[1]["target"] == "t" and audit[1]["ip_address"] == "1.2.3.4"


def test_email_outbox_backoff_and_limits(store):
    assert store.queue_email([], "s", "b") is None
    assert store.queue_email(["  "], "s", "b") is None
    email_id = store.queue_email(["ops@example.com"], "Subject", "Body")
    assert email_id is not None
    assert store.queue_email(["ops@example.com"], "Subject", "Body") is not None
    due = store.get_due_emails(limit=10)
    assert len(due) == 2 and due[0]["recipients"] == ["ops@example.com"]

    store.mark_email_sent(due[0]["id"])
    sent = store.list_email_outbox()
    row = next(r for r in sent if r["id"] == due[0]["id"])
    assert row["status"] == "sent" and row["attempts"] == 1
    assert store.get_due_emails(limit=10)[0]["id"] == due[1]["id"]

    # Failure backs off and eventually fails permanently.
    store.mark_email_failed(due[1]["id"], "timeout", max_attempts=2)
    row = next(r for r in store.list_email_outbox() if r["id"] == due[1]["id"])
    assert row["status"] == "pending" and row["attempts"] == 1
    assert row["last_error"] == "timeout"
    assert store.get_due_emails(limit=10) == []
    store.mark_email_failed(due[1]["id"], "again", max_attempts=2)
    row = next(r for r in store.list_email_outbox() if r["id"] == due[1]["id"])
    assert row["status"] == "failed" and row["attempts"] == 2

    # Missing rows are ignored.
    store.mark_email_sent(99999)
    store.mark_email_failed(99999, "x")


def test_mail_sender_and_outbox_processing(store, monkeypatch):
    # Skipped when SMTP is disabled.
    assert console_mail.process_email_outbox(store)["skipped"] is True
    store.save_smtp_settings(
        {
            "enabled": True,
            "host": "smtp.example.com",
            "port": 587,
            "use_tls": True,
            "use_ssl": False,
            "user": "user@example.com",
            "from_address": "user@example.com",
            "recipients": ["ops@example.com"],
        },
        password="pw",
    )
    assert console_mail.process_email_outbox(store)["sent"] == 0

    sent_calls = []

    def fake_sender(settings, password, recipients, subject, body):
        sent_calls.append((password, recipients, subject))

    store.queue_email(["ops@example.com"], "S1", "B1")
    store.queue_email(["ops@example.com"], "S2", "B2")
    store.mark_email_sent(99999)
    store.mark_email_failed(99999, "x")
    result = console_mail.process_email_outbox(store, sender=fake_sender)
    assert result == {"sent": 2, "failed": 0, "skipped": False}
    assert sent_calls[0][0] == "pw"
    assert all(r["status"] == "sent" for r in store.list_email_outbox())

    store.queue_email(["ops@example.com"], "S3", "B3")

    def bad_sender(*args, **kwargs):
        raise RuntimeError("smtp down")

    result = console_mail.process_email_outbox(store, sender=bad_sender, max_attempts=2)
    assert result == {"sent": 0, "failed": 1, "skipped": False}
    row = store.list_email_outbox()[0]
    assert row["status"] == "pending" and row["last_error"] == "smtp down"


def test_send_smtp_tls_ssl_login(monkeypatch):
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            calls.append(("init", host, port, context is not None))

        def starttls(self, context=None):
            calls.append(("starttls", context is not None))

        def login(self, user, password):
            calls.append(("login", user, password))

        def send_message(self, message, from_addr, recipients):
            calls.append(("send", message["Subject"], from_addr, tuple(recipients)))

        def quit(self):
            calls.append(("quit",))

    monkeypatch.setattr(console_mail.smtplib, "SMTP", FakeSMTP)
    settings = {
        "host": "smtp.example.com",
        "port": 587,
        "use_tls": True,
        "use_ssl": False,
        "user": "u@example.com",
        "from_address": "",
    }
    console_mail.send_smtp(settings, "pw", ["a@b.co", " "], "Hello", "Body")
    assert ("starttls", True) in calls
    assert ("login", "u@example.com", "pw") in calls
    assert ("send", "Hello", "u@example.com", ("a@b.co",)) in calls
    assert ("quit",) in calls

    calls.clear()
    monkeypatch.setattr(console_mail.smtplib, "SMTP_SSL", FakeSMTP)
    console_mail.send_smtp(
        {**settings, "use_ssl": True, "use_tls": False, "from_address": "from@example.com"},
        "pw",
        ["a@b.co"],
        "Hi",
        "Body",
    )
    assert ("init", "smtp.example.com", 587, True) in calls
    assert not any(c[0] == "starttls" for c in calls)

    with pytest.raises(RuntimeError, match="host"):
        console_mail.send_smtp({"host": ""}, "", ["a@b.co"], "s", "b")
    with pytest.raises(RuntimeError, match="from address"):
        console_mail.send_smtp({"host": "h", "user": "", "from_address": ""}, "", ["a@b.co"], "s", "b")
    with pytest.raises(RuntimeError, match="recipients"):
        console_mail.send_smtp({"host": "h", "from_address": "a@b.co"}, "", [], "s", "b")


# ── local agent summary and URL security ─────────────────────────────────────


def test_agent_url_validation_and_summary_privacy(tmp_path, monkeypatch):
    with pytest.raises(console_agent.ConsoleAgentError):
        console_agent.validate_console_url("ftp://console.example.com")
    with pytest.raises(console_agent.ConsoleAgentError):
        console_agent.validate_console_url("https://user:pw@console.example.com")
    with pytest.raises(console_agent.ConsoleAgentError):
        console_agent.validate_console_url("http://console.example.com")
    assert console_agent.validate_console_url("https://console.example.com/") == "https://console.example.com"
    assert console_agent.validate_console_url("http://127.0.0.1:8780", allow_http=True) == "http://127.0.0.1:8780"
    with pytest.raises(console_agent.ConsoleAgentError):
        console_agent.validate_console_url("")

    class FakeManifest:
        def get_runs(self, limit=20):
            return [
                {
                    "id": 1,
                    "started_at": "t1",
                    "finished_at": "t2",
                    "status": "success",
                    "files_transferred": 4,
                    "files_skipped": 1,
                    "files_failed": 0,
                    "bytes_transferred": 100,
                    "duration_seconds": 12,
                    "file_name": "secret.pdf",
                    "original_path": "C:/secret/client.pdf",
                }
            ]

        def get_alerts(self, include_dismissed=False, limit=20):
            return [
                {
                    "id": 2,
                    "level": "error",
                    "title": "Backup failed",
                    "body": "secret body text",
                    "created_at": "c1",
                },
                "bad",
            ]

        def get_security_state(self, key):
            return {"paused": True}

    cfg = SimpleNamespace(
        ssd_path=str(tmp_path),
        encryption_enabled=True,
        console_url="https://console.example.com",
        console_agent_token="gba_token",
    )
    summary = console_agent.build_summary(cfg, FakeManifest())
    text = str(summary)
    assert "secret.pdf" not in text and "client.pdf" not in text
    assert "secret body text" not in text
    assert summary["health"] == {"encryption_enabled": True, "backups_paused": True}
    assert summary["runs"][0]["files_transferred"] == 4
    assert summary["alerts"] == [
        {"id": 2, "level": "error", "title": "Backup failed", "created_at": "c1"}
    ]
    assert summary["disk"]["total_bytes"] is not None

    # Broken manifest never crashes the heartbeat builder.
    class BrokenManifest:
        def get_runs(self, limit=20):
            raise RuntimeError("db broken")

        def get_alerts(self, include_dismissed=False, limit=20):
            raise RuntimeError("db broken")

        def get_security_state(self, key):
            raise RuntimeError("db broken")

    summary2 = console_agent.build_summary(SimpleNamespace(ssd_path="", encryption_enabled=False), BrokenManifest())
    assert summary2["runs"] == [] and summary2["alerts"] == []


def test_agent_enroll_and_heartbeat(monkeypatch):
    console_agent.reset_state_for_tests()
    posted = []

    class FakeConfig:
        ssd_path = ""
        encryption_enabled = False
        console_url = "https://console.example.com"
        console_agent_token = "gba_token"
        console_enabled = True
        console_agent_name = "PC1"
        console_allow_http = False
        console_interval_seconds = 60

    def fake_post(url, payload, token=None, timeout=15):
        posted.append((url, payload, token))
        if url.endswith("/api/agents/enroll"):
            assert "code" in payload and "token" not in payload
            return {"agent_id": 3, "agent_token": "gba_new_token", "name": payload["name"]}
        return {"ok": True, "agent_id": 3, "new_alerts": 0}

    monkeypatch.setattr(console_agent, "_post_json", fake_post)
    monkeypatch.setattr(console_agent.ConfigManager, "save_secret", staticmethod(lambda key, value: True))
    result = console_agent.enroll_agent(
        None, None, "https://console.example.com/", "PC1", "ABCD-EFGH-IJKL", False
    )
    assert result == {"agent_id": 3, "name": "PC1"}
    assert posted[0][0] == "https://console.example.com/api/agents/enroll"
    assert posted[0][1]["name"] == "PC1"
    assert "machine_name" in posted[0][1] and posted[0][1]["app_version"]

    with pytest.raises(console_agent.ConsoleAgentError):
        console_agent.enroll_agent(None, None, "https://c", "", "code")
    with pytest.raises(console_agent.ConsoleAgentError):
        console_agent.enroll_agent(None, None, "https://c", "PC1", "")

    monkeypatch.setattr(console_agent.ConfigManager, "save_secret", staticmethod(lambda key, value: False))
    with pytest.raises(console_agent.ConsoleAgentError, match="credential store"):
        console_agent.enroll_agent(None, None, "https://c", "PC1", "CODE")

    # Heartbeat success, error, missing token, and status shape.
    cfg = FakeConfig()
    result = console_agent.send_heartbeat(cfg, None, None)
    assert result["ok"] is True
    status = console_agent.console_status(cfg)
    assert status["connected"] is True and status["last_error"] is None
    assert status["last_sync"] is not None

    def fail_post(*args, **kwargs):
        raise console_agent.ConsoleAgentError("offline")

    monkeypatch.setattr(console_agent, "_post_json", fail_post)
    with pytest.raises(console_agent.ConsoleAgentError):
        console_agent.send_heartbeat(cfg, None, None)
    assert console_agent.console_status(cfg)["last_error"] == "offline"

    cfg.console_agent_token = ""
    with pytest.raises(console_agent.ConsoleAgentError, match="not enrolled"):
        console_agent.send_heartbeat(cfg, None, None)
    assert console_agent.console_status(cfg)["connected"] is False
    console_agent.reset_state_for_tests()


def test_agent_post_json_errors(monkeypatch):
    class FakeResponse:
        def __init__(self, body):
            self.body = body

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(console_agent.urllib.request, "urlopen", lambda *a, **k: FakeResponse(b'{"ok": true}'))
    assert console_agent._post_json("https://c/api", {"a": 1}) == {"ok": True}
    monkeypatch.setattr(console_agent.urllib.request, "urlopen", lambda *a, **k: FakeResponse(b""))
    assert console_agent._post_json("http://c/api", {"a": 1}) == {}

    import io
    import urllib.error

    def http_error(code, body):
        raise urllib.error.HTTPError("u", code, "err", {}, io.BytesIO(body))

    monkeypatch.setattr(console_agent.urllib.request, "urlopen", lambda *a, **k: http_error(400, b'{"detail": "bad"}'))
    with pytest.raises(console_agent.ConsoleAgentError, match="bad"):
        console_agent._post_json("https://c", {})
    monkeypatch.setattr(console_agent.urllib.request, "urlopen", lambda *a, **k: http_error(500, b"not json"))
    with pytest.raises(console_agent.ConsoleAgentError, match="HTTP 500"):
        console_agent._post_json("https://c", {})

    def url_error(*args, **kwargs):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(console_agent.urllib.request, "urlopen", url_error)
    with pytest.raises(console_agent.ConsoleAgentError, match="Could not reach console"):
        console_agent._post_json("https://c", {})

    def timeout(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(console_agent.urllib.request, "urlopen", timeout)
    with pytest.raises(console_agent.ConsoleAgentError, match="timed out"):
        console_agent._post_json("https://c", {})

    monkeypatch.setattr(console_agent.urllib.request, "urlopen", lambda *a, **k: FakeResponse(b"not json"))
    with pytest.raises(console_agent.ConsoleAgentError, match="invalid response"):
        console_agent._post_json("https://c", {})
