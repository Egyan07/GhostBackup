"""console_store.py — PostgreSQL/SQLite store for the GhostBackup central console."""

import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from auth import (
    generate_totp_secret,
    hash_password,
    hash_token,
    new_recovery_codes,
    normalize_recovery_code,
    totp_matching_counter,
    validate_role,
    verify_password,
)
from console_models import (
    Agent,
    AgentAlert,
    AgentRun,
    AuditLog,
    ConsoleSession,
    ConsoleSetting,
    ConsoleUser,
    EmailOutbox,
    EnrollmentCode,
    utcnow,
)

logger = logging.getLogger("console_store")

DEFAULT_CONSOLE_DATABASE_URL = os.getenv(
    "GHOSTBACKUP_CONSOLE_DATABASE_URL",
    "sqlite:///" + (Path(__file__).parent / "console.db").as_posix(),
)
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{1,80}$")
MAX_EMAIL_ATTEMPTS = 8
EMAIL_BACKOFF_SECONDS = (60, 300, 900, 3600, 14400, 43200, 86400)


def normalize_database_url(url: str) -> str:
    raw = str(url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://"):]
    return raw


def sqlite_url(path: Path) -> str:
    return "sqlite:///" + Path(path).resolve().as_posix()


def run_migrations(database_url: str) -> None:
    cfg = Config()
    cfg.set_main_option(
        "script_location", str(Path(__file__).parent / "console_migrations")
    )
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")


def _dt_iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _username_key(username: str) -> str:
    return str(username or "").strip().lower()


def _optional_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _user_dict(user: ConsoleUser) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "disabled": bool(user.disabled),
        "mfa_enabled": bool(user.totp_enabled),
        "oidc": bool(user.oidc_subject),
        "created_at": _dt_iso(user.created_at),
        "last_login_at": _dt_iso(user.last_login_at),
    }


def _agent_dict(agent: Agent) -> dict:
    return {
        "id": agent.id,
        "name": agent.name,
        "machine_name": agent.machine_name,
        "app_version": agent.app_version,
        "enrolled_at": _dt_iso(agent.enrolled_at),
        "last_seen_at": _dt_iso(agent.last_seen_at),
        "disk_total_bytes": agent.disk_total_bytes,
        "disk_free_bytes": agent.disk_free_bytes,
        "encryption_enabled": None
        if agent.encryption_enabled is None else bool(agent.encryption_enabled),
        "backups_paused": None if agent.backups_paused is None else bool(agent.backups_paused),
        "alert_count": agent.alert_count or 0,
        "last_run_id": agent.last_run_id,
        "last_run_started_at": agent.last_run_started_at,
        "last_run_finished_at": agent.last_run_finished_at,
        "last_run_status": agent.last_run_status,
        "last_run_files_transferred": agent.last_run_files_transferred,
        "last_run_files_skipped": agent.last_run_files_skipped,
        "last_run_files_failed": agent.last_run_files_failed,
        "last_run_bytes_transferred": agent.last_run_bytes_transferred,
        "last_run_duration_seconds": agent.last_run_duration_seconds,
        "last_drill_at": agent.last_drill_at,
        "last_drill_status": agent.last_drill_status,
        "last_drill_files_checked": agent.last_drill_files_checked,
        "last_drill_files_failed": agent.last_drill_files_failed,
    }


def _run_dict(run: AgentRun) -> dict:
    return {
        "id": run.id,
        "agent_id": run.agent_id,
        "local_run_id": run.local_run_id,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "status": run.status,
        "files_transferred": run.files_transferred,
        "files_skipped": run.files_skipped,
        "files_failed": run.files_failed,
        "bytes_transferred": run.bytes_transferred,
        "duration_seconds": run.duration_seconds,
        "received_at": _dt_iso(run.received_at),
    }


def _alert_dict(alert: AgentAlert, agent_name: Optional[str] = None) -> dict:
    data = {
        "id": alert.id,
        "agent_id": alert.agent_id,
        "local_alert_id": alert.local_alert_id,
        "level": alert.level,
        "title": alert.title,
        "created_at": alert.created_at,
        "received_at": _dt_iso(alert.received_at),
        "dismissed": bool(alert.dismissed),
    }
    if agent_name is not None:
        data["agent_name"] = agent_name
    return data


class ConsoleStore:
    def __init__(
        self,
        database_url: Optional[str] = None,
        migrate: bool = True,
        secret_key: Optional[bytes] = None,
    ):
        self.database_url = normalize_database_url(
            database_url or DEFAULT_CONSOLE_DATABASE_URL
        )
        if self.database_url.startswith("sqlite"):
            logger.warning(
                "Console is using SQLite. Use PostgreSQL (GHOSTBACKUP_CONSOLE_DATABASE_URL) "
                "in production."
            )
            kwargs: dict = {
                "future": True,
                "connect_args": {"check_same_thread": False},
            }
            if self.database_url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
            self._engine = create_engine(self.database_url, **kwargs)
        else:
            self._engine = create_engine(
                self.database_url, future=True, pool_pre_ping=True
            )
        if migrate:
            run_migrations(self.database_url)
        self._SessionLocal = sessionmaker(
            bind=self._engine, expire_on_commit=False, class_=Session
        )
        self._secret_key = self._load_secret_key(secret_key)

    def _load_secret_key(self, provided: Optional[bytes]) -> bytes:
        if provided:
            Fernet(provided)
            return provided
        env_key = os.getenv("GHOSTBACKUP_CONSOLE_SECRET_KEY", "").strip()
        if env_key:
            key = env_key.encode("ascii")
            Fernet(key)
            return key
        if self.database_url.startswith("sqlite"):
            path_part = self.database_url.split("///", 1)[-1]
            if path_part and path_part != ":memory:":
                key_path = Path(path_part).with_suffix(".key")
                try:
                    if key_path.exists():
                        key = key_path.read_bytes().strip()
                        Fernet(key)
                        return key
                    key = Fernet.generate_key()
                    key_path.parent.mkdir(parents=True, exist_ok=True)
                    key_path.write_bytes(key)
                    try:
                        os.chmod(key_path, 0o600)
                    except OSError:
                        pass
                    return key
                except OSError:
                    pass
        raise RuntimeError(
            "GHOSTBACKUP_CONSOLE_SECRET_KEY is required in production. "
            'Generate a key with: python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"'
        )

    def _encrypt_text(self, plaintext: str) -> str:
        return Fernet(self._secret_key).encrypt(plaintext.encode("utf-8")).decode("ascii")

    def _decrypt_text(self, token: Optional[str]) -> str:
        if not token:
            return ""
        try:
            return Fernet(self._secret_key).decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return ""

    def close(self) -> None:
        self._engine.dispose()

    # ── Users ────────────────────────────────────────────────────────────────

    def count_users(self) -> int:
        with self._SessionLocal() as session:
            return int(session.scalar(select(func.count()).select_from(ConsoleUser)) or 0)

    def list_users(self) -> list[dict]:
        with self._SessionLocal() as session:
            rows = session.scalars(select(ConsoleUser).order_by(ConsoleUser.id)).all()
        return [_user_dict(row) for row in rows]

    def get_user(self, user_id: int) -> Optional[dict]:
        with self._SessionLocal() as session:
            row = session.get(ConsoleUser, int(user_id))
        return _user_dict(row) if row else None

    def get_user_by_username(self, username: str) -> Optional[dict]:
        with self._SessionLocal() as session:
            row = session.scalar(
                select(ConsoleUser).where(ConsoleUser.username_key == _username_key(username))
            )
        return _user_dict(row) if row else None

    def create_user(
        self,
        username: str,
        display_name: str,
        password: str,
        role: str = "viewer",
    ) -> dict:
        username = str(username or "").strip()
        if not USERNAME_RE.fullmatch(username):
            raise ValueError(
                "Username must be 1-80 characters using letters, numbers, . _ @ or -."
            )
        validate_role(role)
        password_hash = hash_password(password)
        with self._SessionLocal() as session:
            user = ConsoleUser(
                username=username,
                username_key=_username_key(username),
                display_name=(str(display_name or username).strip() or username)[:120],
                password_hash=password_hash,
                role=role,
                disabled=False,
                created_at=utcnow(),
            )
            session.add(user)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("Username already exists.") from exc
            session.refresh(user)
            return _user_dict(user)

    def update_user(
        self,
        user_id: int,
        display_name: Optional[str] = None,
        role: Optional[str] = None,
        disabled: Optional[bool] = None,
        password: Optional[str] = None,
    ) -> Optional[dict]:
        if role is not None:
            validate_role(role)
        new_hash = hash_password(password) if password else None
        with self._SessionLocal() as session:
            user = session.get(ConsoleUser, int(user_id))
            if user is None:
                return None
            losing_admin = (
                user.role == "admin"
                and not user.disabled
                and ((role is not None and role != "admin") or disabled is True)
            )
            if losing_admin:
                others = session.scalar(
                    select(func.count())
                    .select_from(ConsoleUser)
                    .where(
                        ConsoleUser.role == "admin",
                        ConsoleUser.disabled.is_(False),
                        ConsoleUser.id != user.id,
                    )
                )
                if int(others or 0) == 0:
                    raise ValueError("Cannot remove the last active admin.")
            if display_name is not None:
                user.display_name = str(display_name).strip()[:120]
            if role is not None:
                user.role = role
            if disabled is not None:
                user.disabled = bool(disabled)
                if disabled:
                    session.execute(
                        delete(ConsoleSession).where(ConsoleSession.user_id == user.id)
                    )
            if new_hash is not None:
                user.password_hash = new_hash
                user.failed_login_count = 0
                user.locked_until = None
            session.commit()
            session.refresh(user)
            return _user_dict(user)

    def delete_user_sessions(self, user_id: int) -> None:
        with self._SessionLocal() as session:
            session.execute(
                delete(ConsoleSession).where(ConsoleSession.user_id == int(user_id))
            )
            session.commit()

    def get_user_by_oidc(self, issuer: str, subject: str) -> Optional[dict]:
        with self._SessionLocal() as session:
            user = session.scalar(
                select(ConsoleUser).where(
                    ConsoleUser.oidc_issuer == str(issuer or ""),
                    ConsoleUser.oidc_subject == str(subject or ""),
                )
            )
        return _user_dict(user) if user else None

    def create_oidc_user(
        self,
        issuer: str,
        subject: str,
        username: str,
        display_name: str,
        role: str = "viewer",
    ) -> dict:
        username = str(username or "").strip()
        if not USERNAME_RE.fullmatch(username):
            raise ValueError(
                "Username must be 1-80 characters using letters, numbers, . _ @ or -."
            )
        validate_role(role)
        issuer = str(issuer or "").strip()
        subject = str(subject or "").strip()
        if not issuer or not subject:
            raise ValueError("OIDC identity is missing.")
        with self._SessionLocal() as session:
            user = ConsoleUser(
                username=username,
                username_key=_username_key(username),
                display_name=(str(display_name or username).strip() or username)[:120],
                password_hash=hash_password(secrets.token_urlsafe(32)),
                role=role,
                disabled=False,
                oidc_issuer=issuer,
                oidc_subject=subject,
                created_at=utcnow(),
            )
            session.add(user)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("An account already exists for this identity or username.") from exc
            session.refresh(user)
            return _user_dict(user)

    def consume_oidc_state(self, state_hash: str) -> Optional[dict]:
        with self._SessionLocal() as session:
            row = session.get(ConsoleSetting, f"oidc_state:{state_hash}")
            if row is None:
                return None
            session.delete(row)
            session.commit()
            try:
                data = json.loads(row.value)
            except (TypeError, ValueError):
                return None
        if not isinstance(data, dict) or float(data.get("expires_at", 0)) < time.time():
            return None
        return data

    def create_oidc_state(self, state_hash: str, data: dict) -> None:
        now = time.time()
        payload = {**data, "expires_at": now + 600}
        with self._SessionLocal() as session:
            rows = session.scalars(
                select(ConsoleSetting).where(ConsoleSetting.key.like("oidc_state:%"))
            ).all()
            for row in rows:
                try:
                    stored = json.loads(row.value)
                except (TypeError, ValueError):
                    stored = {}
                if not isinstance(stored, dict) or float(stored.get("expires_at", 0)) < now:
                    session.delete(row)
            session.merge(
                ConsoleSetting(key=f"oidc_state:{state_hash}", value=json.dumps(payload))
            )
            session.commit()

    def create_oidc_login(self, code_hash: str, user_id: int) -> None:
        payload = {"user_id": int(user_id), "expires_at": time.time() + 120}
        with self._SessionLocal() as session:
            session.merge(
                ConsoleSetting(key=f"oidc_login:{code_hash}", value=json.dumps(payload))
            )
            session.commit()

    def consume_oidc_login(self, code_hash: str) -> Optional[int]:
        with self._SessionLocal() as session:
            row = session.get(ConsoleSetting, f"oidc_login:{code_hash}")
            if row is None:
                return None
            session.delete(row)
            session.commit()
            try:
                data = json.loads(row.value)
            except (TypeError, ValueError):
                return None
        if not isinstance(data, dict) or float(data.get("expires_at", 0)) < time.time():
            return None
        try:
            return int(data.get("user_id"))
        except (TypeError, ValueError):
            return None

    def _verify_mfa_code(self, user: ConsoleUser, code: str) -> bool:
        secret = self._decrypt_text(user.totp_secret)
        if secret:
            counter = totp_matching_counter(secret, code)
            if counter is not None:
                if user.totp_last_counter is not None and counter <= user.totp_last_counter:
                    return False
                user.totp_last_counter = counter
                return True
        normalized = normalize_recovery_code(code)
        if not normalized:
            return False
        digest = hash_token(normalized)
        try:
            hashes = json.loads(user.totp_recovery_codes or "[]")
        except (TypeError, ValueError):
            return False
        if not isinstance(hashes, list):
            return False
        for index, stored in enumerate(hashes):
            if isinstance(stored, str) and hmac.compare_digest(digest, stored):
                remaining = hashes[:index] + hashes[index + 1:]
                user.totp_recovery_codes = json.dumps(remaining)
                return True
        return False

    def authenticate(self, username: str, password: str, code: Optional[str] = None) -> dict:
        """Return {user: dict|None, reason: str}. Locks an account after 5 failures."""
        now = utcnow()
        with self._SessionLocal() as session:
            user = session.scalar(
                select(ConsoleUser).where(ConsoleUser.username_key == _username_key(username))
            )
            if user is None or user.oidc_subject:
                return {"user": None, "reason": "invalid"}
            if user.disabled:
                return {"user": None, "reason": "disabled"}
            if user.locked_until is not None and user.locked_until > now:
                return {"user": None, "reason": "locked"}
            if not verify_password(password, user.password_hash):
                user.failed_login_count = (user.failed_login_count or 0) + 1
                if user.failed_login_count >= 5:
                    user.locked_until = now + timedelta(minutes=15)
                    user.failed_login_count = 0
                session.commit()
                return {"user": None, "reason": "invalid"}
            if user.totp_enabled:
                if not code or not str(code).strip():
                    return {"user": None, "reason": "mfa_required"}
                if not self._verify_mfa_code(user, str(code)):
                    user.failed_login_count = (user.failed_login_count or 0) + 1
                    if user.failed_login_count >= 5:
                        user.locked_until = now + timedelta(minutes=15)
                        user.failed_login_count = 0
                    session.commit()
                    return {"user": None, "reason": "mfa_invalid"}
            user.failed_login_count = 0
            user.locked_until = None
            user.last_login_at = now
            session.commit()
            session.refresh(user)
            return {"user": _user_dict(user), "reason": "ok"}

    def start_mfa_setup(self, user_id: int) -> Optional[str]:
        with self._SessionLocal() as session:
            user = session.get(ConsoleUser, int(user_id))
            if user is None:
                return None
            if user.oidc_subject:
                raise ValueError("This account uses SSO. Manage MFA at your identity provider.")
            if user.totp_enabled:
                raise ValueError("MFA is already enabled.")
            secret = generate_totp_secret()
            user.totp_secret = self._encrypt_text(secret)
            user.totp_enabled = False
            user.totp_recovery_codes = None
            user.totp_last_counter = None
            session.commit()
            return secret

    def verify_mfa_setup(self, user_id: int, code: str) -> Optional[list[str]]:
        with self._SessionLocal() as session:
            user = session.get(ConsoleUser, int(user_id))
            if user is None:
                return None
            if user.oidc_subject:
                raise ValueError("This account uses SSO. Manage MFA at your identity provider.")
            if user.totp_enabled:
                raise ValueError("MFA is already enabled.")
            secret = self._decrypt_text(user.totp_secret)
            counter = totp_matching_counter(secret, code) if secret else None
            if counter is None:
                return None
            codes = new_recovery_codes()
            user.totp_enabled = True
            user.totp_last_counter = counter
            user.totp_recovery_codes = json.dumps(
                [hash_token(normalize_recovery_code(item)) for item in codes]
            )
            session.commit()
            return codes

    def reset_mfa(self, user_id: int) -> Optional[dict]:
        with self._SessionLocal() as session:
            user = session.get(ConsoleUser, int(user_id))
            if user is None:
                return None
            user.totp_secret = None
            user.totp_enabled = False
            user.totp_recovery_codes = None
            user.totp_last_counter = None
            user.failed_login_count = 0
            user.locked_until = None
            session.execute(delete(ConsoleSession).where(ConsoleSession.user_id == user.id))
            session.commit()
            session.refresh(user)
            return _user_dict(user)

    def active_admin_count(self, exclude_user_id: Optional[int] = None) -> int:
        with self._SessionLocal() as session:
            stmt = (
                select(func.count())
                .select_from(ConsoleUser)
                .where(ConsoleUser.role == "admin", ConsoleUser.disabled.is_(False))
            )
            if exclude_user_id is not None:
                stmt = stmt.where(ConsoleUser.id != int(exclude_user_id))
            return int(session.scalar(stmt) or 0)

    # ── Sessions ─────────────────────────────────────────────────────────────

    def create_session(self, user_id: int, token_hash: str, hours: int = 12) -> str:
        now = utcnow()
        expires = now + timedelta(hours=hours)
        with self._SessionLocal() as session:
            session.execute(delete(ConsoleSession).where(ConsoleSession.expires_at <= now))
            session.add(
                ConsoleSession(
                    token_hash=token_hash,
                    user_id=int(user_id),
                    created_at=now,
                    expires_at=expires,
                )
            )
            session.commit()
        return _dt_iso(expires) or ""

    def get_session_user(self, token_hash: str) -> Optional[dict]:
        now = utcnow()
        with self._SessionLocal() as session:
            row = session.execute(
                select(ConsoleUser, ConsoleSession)
                .join(ConsoleSession, ConsoleSession.user_id == ConsoleUser.id)
                .where(
                    ConsoleSession.token_hash == token_hash,
                    ConsoleSession.expires_at > now,
                    ConsoleUser.disabled.is_(False),
                )
            ).first()
        if row is None:
            return None
        return _user_dict(row[0])

    def delete_session(self, token_hash: str) -> bool:
        with self._SessionLocal() as session:
            result = session.execute(
                delete(ConsoleSession).where(ConsoleSession.token_hash == token_hash)
            )
            session.commit()
            return bool(result.rowcount)

    # ── Enrollment ───────────────────────────────────────────────────────────

    def create_enrollment_code(
        self, code_hash: str, created_by: Optional[int], label: str, expires_at: datetime
    ) -> dict:
        with self._SessionLocal() as session:
            row = EnrollmentCode(
                code_hash=code_hash,
                label=str(label or "").strip()[:120],
                created_by=int(created_by) if created_by is not None else None,
                created_at=utcnow(),
                expires_at=expires_at,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return {
                "id": row.id,
                "label": row.label,
                "created_at": _dt_iso(row.created_at),
                "expires_at": _dt_iso(row.expires_at),
                "used_at": None,
                "used_by_agent_id": None,
            }

    def list_enrollment_codes(self, limit: int = 50) -> list[dict]:
        with self._SessionLocal() as session:
            rows = session.execute(
                select(EnrollmentCode, Agent.name)
                .outerjoin(Agent, Agent.id == EnrollmentCode.used_by_agent_id)
                .order_by(EnrollmentCode.id.desc())
                .limit(max(1, min(int(limit), 200)))
            ).all()
        return [
            {
                "id": code.id,
                "label": code.label,
                "created_at": _dt_iso(code.created_at),
                "expires_at": _dt_iso(code.expires_at),
                "used_at": _dt_iso(code.used_at),
                "used_by_agent_id": code.used_by_agent_id,
                "used_by_name": agent_name,
            }
            for code, agent_name in rows
        ]

    def enroll_agent(
        self,
        code_hash: str,
        name: str,
        machine_name: str,
        app_version: str,
        token_hash: str,
    ) -> Optional[dict]:
        now = utcnow()
        name = str(name or "").strip()
        name_key = name.lower()
        with self._SessionLocal() as session:
            code = session.scalar(
                select(EnrollmentCode).where(
                    EnrollmentCode.code_hash == code_hash,
                    EnrollmentCode.used_at.is_(None),
                    EnrollmentCode.expires_at > now,
                )
            )
            if code is None:
                return None
            duplicate = session.scalar(select(Agent).where(Agent.name_key == name_key))
            if duplicate is not None:
                raise ValueError("An agent with this name is already enrolled.")
            agent = Agent(
                name=name,
                name_key=name_key,
                machine_name=str(machine_name or "")[:120],
                app_version=str(app_version or "")[:40],
                token_hash=token_hash,
                enrolled_at=now,
            )
            session.add(agent)
            try:
                session.flush()
                code.used_at = now
                code.used_by_agent_id = agent.id
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("Could not enroll this agent.") from exc
            session.refresh(agent)
            return _agent_dict(agent)

    # ── Agents and reports ───────────────────────────────────────────────────

    def get_agent(self, agent_id: int) -> Optional[dict]:
        with self._SessionLocal() as session:
            row = session.get(Agent, int(agent_id))
        return _agent_dict(row) if row else None

    def get_agent_by_token_hash(self, token_hash: str) -> Optional[dict]:
        with self._SessionLocal() as session:
            row = session.scalar(select(Agent).where(Agent.token_hash == token_hash))
        return _agent_dict(row) if row else None

    def list_agents(self) -> list[dict]:
        with self._SessionLocal() as session:
            rows = session.scalars(select(Agent).order_by(Agent.name)).all()
        return [_agent_dict(row) for row in rows]

    def rotate_agent_token(self, agent_id: int, token_hash: str) -> Optional[dict]:
        with self._SessionLocal() as session:
            row = session.get(Agent, int(agent_id))
            if row is None:
                return None
            row.token_hash = token_hash
            session.commit()
            session.refresh(row)
            return _agent_dict(row)

    def remove_agent(self, agent_id: int) -> bool:
        with self._SessionLocal() as session:
            row = session.get(Agent, int(agent_id))
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def ingest_heartbeat(self, agent_id: int, payload: dict) -> Optional[dict]:
        now = utcnow()
        runs = payload.get("runs") or []
        alerts = payload.get("alerts") or []
        disk = payload.get("disk") or {}
        health = payload.get("health") or {}
        drill = payload.get("drill") or {}
        last_run = runs[0] if isinstance(runs, list) and runs else None
        new_alerts: list[dict] = []
        with self._SessionLocal() as session:
            agent = session.get(Agent, int(agent_id))
            if agent is None:
                return None
            agent.machine_name = str(payload.get("machine_name") or "")[:120]
            agent.app_version = str(payload.get("app_version") or "")[:40]
            agent.last_seen_at = now
            agent.disk_total_bytes = _optional_int(disk.get("total_bytes"))
            agent.disk_free_bytes = _optional_int(disk.get("free_bytes"))
            agent.encryption_enabled = bool(health.get("encryption_enabled"))
            agent.backups_paused = bool(health.get("backups_paused"))
            agent.last_run_id = (
                _optional_int(last_run.get("id")) if isinstance(last_run, dict) else None
            )
            agent.last_run_started_at = (
                str(last_run.get("started_at") or "")[:60]
                if isinstance(last_run, dict) else None
            )
            agent.last_run_finished_at = (
                str(last_run.get("finished_at") or "")[:60]
                if isinstance(last_run, dict) else None
            )
            agent.last_run_status = (
                str(last_run.get("status") or "")[:30]
                if isinstance(last_run, dict) else None
            )
            agent.last_run_files_transferred = (
                _optional_int(last_run.get("files_transferred"), 0)
                if isinstance(last_run, dict) else 0
            )
            agent.last_run_files_skipped = (
                _optional_int(last_run.get("files_skipped"), 0)
                if isinstance(last_run, dict) else 0
            )
            agent.last_run_files_failed = (
                _optional_int(last_run.get("files_failed"), 0)
                if isinstance(last_run, dict) else 0
            )
            agent.last_run_bytes_transferred = (
                _optional_int(last_run.get("bytes_transferred"), 0)
                if isinstance(last_run, dict) else 0
            )
            agent.last_run_duration_seconds = (
                _optional_int(last_run.get("duration_seconds"), 0)
                if isinstance(last_run, dict) else 0
            )
            if isinstance(drill, dict) and drill:
                agent.last_drill_at = (
                    str(drill.get("checked_at") or drill.get("last_completed") or "")[:60]
                    or None
                )
                agent.last_drill_status = str(drill.get("status") or "")[:20] or None
                agent.last_drill_files_checked = _optional_int(drill.get("files_checked"), 0)
                agent.last_drill_files_failed = _optional_int(drill.get("files_failed"), 0)

            seen_run_ids: set[int] = set()
            for run in runs if isinstance(runs, list) else []:
                if not isinstance(run, dict) or run.get("id") is None:
                    continue
                local_id = _optional_int(run.get("id"))
                if local_id is None or local_id in seen_run_ids:
                    continue
                seen_run_ids.add(local_id)
                existing = session.scalar(
                    select(AgentRun).where(
                        AgentRun.agent_id == agent.id,
                        AgentRun.local_run_id == local_id,
                    )
                )
                if existing is None:
                    existing = AgentRun(
                        agent_id=agent.id,
                        local_run_id=local_id,
                        received_at=now,
                    )
                    session.add(existing)
                existing.started_at = str(run.get("started_at") or "")[:60] or None
                existing.finished_at = str(run.get("finished_at") or "")[:60] or None
                existing.status = str(run.get("status") or "")[:30]
                existing.files_transferred = _optional_int(run.get("files_transferred"), 0) or 0
                existing.files_skipped = _optional_int(run.get("files_skipped"), 0) or 0
                existing.files_failed = _optional_int(run.get("files_failed"), 0) or 0
                existing.bytes_transferred = _optional_int(run.get("bytes_transferred"), 0) or 0
                existing.duration_seconds = _optional_int(run.get("duration_seconds"), 0) or 0
                existing.received_at = now

            for alert in alerts if isinstance(alerts, list) else []:
                if not isinstance(alert, dict) or alert.get("id") is None:
                    continue
                local_alert_id = _optional_int(alert.get("id"))
                if local_alert_id is None:
                    continue
                level = str(alert.get("level") or "info")[:20]
                title = str(alert.get("title") or "")[:200]
                created_at = str(alert.get("created_at") or "")[:60] or None
                existing_alert = session.scalar(
                    select(AgentAlert).where(
                        AgentAlert.agent_id == agent.id,
                        AgentAlert.local_alert_id == local_alert_id,
                    )
                )
                if existing_alert is None:
                    new_alert = AgentAlert(
                        agent_id=agent.id,
                        local_alert_id=local_alert_id,
                        level=level,
                        title=title,
                        created_at=created_at,
                        received_at=now,
                        dismissed=False,
                    )
                    session.add(new_alert)
                    session.flush()
                    new_alerts.append(_alert_dict(new_alert, agent.name))
                else:
                    existing_alert.level = level
                    existing_alert.title = title
                    existing_alert.created_at = created_at

            session.flush()
            open_alerts = session.scalar(
                select(func.count())
                .select_from(AgentAlert)
                .where(AgentAlert.agent_id == agent.id, AgentAlert.dismissed.is_(False))
            )
            agent.alert_count = int(open_alerts or 0)
            session.commit()
            session.refresh(agent)
            return {"agent": _agent_dict(agent), "new_alerts": new_alerts}

    def get_agent_runs(self, agent_id: int, limit: int = 20) -> list[dict]:
        with self._SessionLocal() as session:
            rows = session.scalars(
                select(AgentRun)
                .where(AgentRun.agent_id == int(agent_id))
                .order_by(func.coalesce(AgentRun.started_at, "").desc(), AgentRun.id.desc())
                .limit(max(1, min(int(limit), 200)))
            ).all()
        return [_run_dict(row) for row in rows]

    def get_agent_alerts(
        self, agent_id: int, include_dismissed: bool = False, limit: int = 50
    ) -> list[dict]:
        with self._SessionLocal() as session:
            stmt = select(AgentAlert).where(AgentAlert.agent_id == int(agent_id))
            if not include_dismissed:
                stmt = stmt.where(AgentAlert.dismissed.is_(False))
            rows = session.scalars(
                stmt.order_by(func.coalesce(AgentAlert.created_at, "").desc(), AgentAlert.id.desc())
                .limit(max(1, min(int(limit), 200)))
            ).all()
        return [_alert_dict(row) for row in rows]

    def list_alerts(self, include_dismissed: bool = False, limit: int = 100) -> list[dict]:
        with self._SessionLocal() as session:
            stmt = select(AgentAlert, Agent.name).join(Agent, Agent.id == AgentAlert.agent_id)
            if not include_dismissed:
                stmt = stmt.where(AgentAlert.dismissed.is_(False))
            rows = session.execute(
                stmt.order_by(
                    func.coalesce(AgentAlert.created_at, "").desc(),
                    AgentAlert.id.desc(),
                ).limit(max(1, min(int(limit), 500)))
            ).all()
        return [_alert_dict(alert, name) for alert, name in rows]

    def dismiss_alert(self, alert_id: int, user_id: Optional[int] = None) -> bool:
        with self._SessionLocal() as session:
            alert = session.get(AgentAlert, int(alert_id))
            if alert is None:
                return False
            alert.dismissed = True
            alert.dismissed_by = user_id
            alert.dismissed_at = utcnow()
            agent = session.get(Agent, alert.agent_id)
            if agent is not None:
                open_alerts = session.scalar(
                    select(func.count())
                    .select_from(AgentAlert)
                    .where(
                        AgentAlert.agent_id == agent.id,
                        AgentAlert.dismissed.is_(False),
                    )
                )
                agent.alert_count = int(open_alerts or 0)
            session.commit()
            return True

    def dismiss_all_alerts(self, user_id: Optional[int] = None) -> int:
        now = utcnow()
        with self._SessionLocal() as session:
            alerts = session.scalars(
                select(AgentAlert).where(AgentAlert.dismissed.is_(False))
            ).all()
            for alert in alerts:
                alert.dismissed = True
                alert.dismissed_by = user_id
                alert.dismissed_at = now
            agents = session.scalars(select(Agent)).all()
            for agent in agents:
                agent.alert_count = 0
            session.commit()
            return len(alerts)

    # ── Settings, secrets, audit, email outbox ───────────────────────────────

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._SessionLocal() as session:
            row = session.get(ConsoleSetting, key)
        if row is None:
            return default
        try:
            return json.loads(row.value)
        except (TypeError, ValueError):
            return default

    def set_setting(self, key: str, value: Any) -> None:
        text = json.dumps(value)
        with self._SessionLocal() as session:
            row = session.get(ConsoleSetting, key)
            if row is None:
                session.add(ConsoleSetting(key=key, value=text))
            else:
                row.value = text
            session.commit()

    def set_secret(self, key: str, plaintext: str) -> None:
        token = Fernet(self._secret_key).encrypt(plaintext.encode("utf-8")).decode("ascii")
        self.set_setting(key, token)

    def get_secret(self, key: str) -> str:
        raw = self.get_setting(key)
        if not isinstance(raw, str) or not raw:
            return ""
        try:
            return Fernet(self._secret_key).decrypt(raw.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return ""

    def get_smtp_settings(self) -> dict:
        raw = self.get_setting("smtp", {}) or {}
        if not isinstance(raw, dict):
            raw = {}
        recipients = raw.get("recipients")
        return {
            "enabled": bool(raw.get("enabled", False)),
            "host": str(raw.get("host", "") or ""),
            "port": _optional_int(raw.get("port"), 587) or 587,
            "use_tls": bool(raw.get("use_tls", True)),
            "use_ssl": bool(raw.get("use_ssl", False)),
            "user": str(raw.get("user", "") or ""),
            "from_address": str(raw.get("from_address", "") or ""),
            "recipients": [str(r) for r in recipients if str(r).strip()]
            if isinstance(recipients, list) else [],
            "has_password": bool(self.get_secret("smtp_password")),
        }

    def save_smtp_settings(
        self,
        settings: dict,
        password: Optional[str] = None,
        clear_password: bool = False,
    ) -> dict:
        data = {
            "enabled": bool(settings.get("enabled", False)),
            "host": str(settings.get("host", "") or "").strip()[:255],
            "port": _optional_int(settings.get("port"), 587) or 587,
            "use_tls": bool(settings.get("use_tls", True)),
            "use_ssl": bool(settings.get("use_ssl", False)),
            "user": str(settings.get("user", "") or "").strip()[:255],
            "from_address": str(settings.get("from_address", "") or "").strip()[:255],
            "recipients": [
                str(r).strip()[:255]
                for r in (settings.get("recipients") or [])
                if str(r).strip()
            ],
        }
        self.set_setting("smtp", data)
        if clear_password:
            self.set_setting("smtp_password", "")
        elif password:
            self.set_secret("smtp_password", password)
        return self.get_smtp_settings()

    def get_smtp_password(self) -> str:
        return self.get_secret("smtp_password")

    def add_audit(
        self,
        actor: Optional[dict],
        action: str,
        target: str = "",
        detail: Any = "",
        ip_address: str = "",
    ) -> None:
        detail_text = detail if isinstance(detail, str) else json.dumps(detail)
        with self._SessionLocal() as session:
            session.add(
                AuditLog(
                    created_at=utcnow(),
                    actor_user_id=(actor or {}).get("id"),
                    actor_name=str((actor or {}).get("username") or ""),
                    action=str(action)[:80],
                    target=str(target)[:200],
                    detail=detail_text[:4000],
                    ip_address=str(ip_address or "")[:64],
                )
            )
            session.commit()

    def list_audit(self, limit: int = 100) -> list[dict]:
        with self._SessionLocal() as session:
            rows = session.scalars(
                select(AuditLog).order_by(AuditLog.id.desc()).limit(max(1, min(int(limit), 500)))
            ).all()
        return [
            {
                "id": row.id,
                "created_at": _dt_iso(row.created_at),
                "actor_user_id": row.actor_user_id,
                "actor_name": row.actor_name,
                "action": row.action,
                "target": row.target,
                "detail": row.detail,
                "ip_address": row.ip_address,
            }
            for row in rows
        ]

    def queue_email(self, recipients: list[str], subject: str, body: str) -> Optional[int]:
        clean = [str(r).strip() for r in recipients if str(r).strip()]
        if not clean:
            return None
        now = utcnow()
        with self._SessionLocal() as session:
            row = EmailOutbox(
                created_at=now,
                recipients=json.dumps(clean),
                subject=subject[:300],
                body=body,
                status="pending",
                attempts=0,
                next_attempt_at=now,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return row.id

    def get_due_emails(self, limit: int = 20) -> list[dict]:
        now = utcnow()
        with self._SessionLocal() as session:
            rows = session.scalars(
                select(EmailOutbox)
                .where(
                    EmailOutbox.status == "pending",
                    EmailOutbox.next_attempt_at <= now,
                )
                .order_by(EmailOutbox.next_attempt_at, EmailOutbox.id)
                .limit(max(1, min(int(limit), 100)))
            ).all()
        return [
            {
                "id": row.id,
                "recipients": json.loads(row.recipients or "[]"),
                "subject": row.subject,
                "body": row.body,
                "attempts": row.attempts,
            }
            for row in rows
        ]

    def mark_email_sent(self, email_id: int) -> None:
        with self._SessionLocal() as session:
            row = session.get(EmailOutbox, int(email_id))
            if row is None:
                return
            row.status = "sent"
            row.sent_at = utcnow()
            row.last_error = None
            row.attempts = (row.attempts or 0) + 1
            session.commit()

    def mark_email_failed(
        self, email_id: int, error: str, max_attempts: int = MAX_EMAIL_ATTEMPTS
    ) -> None:
        now = utcnow()
        with self._SessionLocal() as session:
            row = session.get(EmailOutbox, int(email_id))
            if row is None:
                return
            attempts = (row.attempts or 0) + 1
            row.attempts = attempts
            row.last_error = str(error)[:1000]
            if attempts >= max_attempts:
                row.status = "failed"
            else:
                delay = EMAIL_BACKOFF_SECONDS[min(attempts - 1, len(EMAIL_BACKOFF_SECONDS) - 1)]
                row.status = "pending"
                row.next_attempt_at = now + timedelta(seconds=delay)
            session.commit()

    def list_email_outbox(self, limit: int = 50) -> list[dict]:
        with self._SessionLocal() as session:
            rows = session.scalars(
                select(EmailOutbox).order_by(EmailOutbox.id.desc()).limit(max(1, min(int(limit), 200)))
            ).all()
        return [
            {
                "id": row.id,
                "created_at": _dt_iso(row.created_at),
                "recipients": json.loads(row.recipients or "[]"),
                "subject": row.subject,
                "status": row.status,
                "attempts": row.attempts,
                "last_error": row.last_error,
                "sent_at": _dt_iso(row.sent_at),
            }
            for row in rows
        ]
