"""SQLAlchemy models for the GhostBackup central console (PostgreSQL in production)."""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


def utcnow() -> datetime:
    """Return a naive UTC datetime for consistent storage on PostgreSQL and SQLite."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ConsoleUser(Base):
    __tablename__ = "console_users"
    __table_args__ = (
        UniqueConstraint("oidc_issuer", "oidc_subject", name="uq_console_users_oidc"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(80), nullable=False)
    username_key = Column(String(80), nullable=False, unique=True, index=True)
    display_name = Column(String(120), nullable=False, default="")
    password_hash = Column(Text, nullable=False)
    role = Column(String(20), nullable=False, default="viewer")
    disabled = Column(Boolean, nullable=False, default=False)
    failed_login_count = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime, nullable=True)
    totp_secret = Column(Text, nullable=True)
    totp_enabled = Column(Boolean, nullable=False, default=False)
    totp_recovery_codes = Column(Text, nullable=True)
    totp_last_counter = Column(Integer, nullable=True)
    oidc_issuer = Column(Text, nullable=True)
    oidc_subject = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_login_at = Column(DateTime, nullable=True)


class ConsoleSession(Base):
    __tablename__ = "console_sessions"

    token_hash = Column(String(64), primary_key=True)
    user_id = Column(
        Integer,
        ForeignKey("console_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(DateTime, nullable=False, default=utcnow)
    expires_at = Column(DateTime, nullable=False, index=True)


class EnrollmentCode(Base):
    __tablename__ = "console_enrollment_codes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code_hash = Column(String(64), nullable=False, unique=True, index=True)
    label = Column(String(120), nullable=False, default="")
    created_by = Column(Integer, ForeignKey("console_users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    used_by_agent_id = Column(Integer, nullable=True)


class Agent(Base):
    __tablename__ = "console_agents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(80), nullable=False)
    name_key = Column(String(80), nullable=False, unique=True, index=True)
    machine_name = Column(String(120), nullable=False, default="")
    app_version = Column(String(40), nullable=False, default="")
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    enrolled_at = Column(DateTime, nullable=False, default=utcnow)
    last_seen_at = Column(DateTime, nullable=True, index=True)
    disk_total_bytes = Column(Integer, nullable=True)
    disk_free_bytes = Column(Integer, nullable=True)
    encryption_enabled = Column(Boolean, nullable=True)
    backups_paused = Column(Boolean, nullable=True)
    alert_count = Column(Integer, nullable=False, default=0)
    last_run_id = Column(Integer, nullable=True)
    last_run_started_at = Column(String(60), nullable=True)
    last_run_finished_at = Column(String(60), nullable=True)
    last_run_status = Column(String(30), nullable=True)
    last_run_files_transferred = Column(Integer, nullable=True)
    last_run_files_skipped = Column(Integer, nullable=True)
    last_run_files_failed = Column(Integer, nullable=True)
    last_run_bytes_transferred = Column(Integer, nullable=True)
    last_run_duration_seconds = Column(Integer, nullable=True)
    last_drill_at = Column(String(60), nullable=True)
    last_drill_status = Column(String(20), nullable=True)
    last_drill_files_checked = Column(Integer, nullable=True)
    last_drill_files_failed = Column(Integer, nullable=True)


class AgentRun(Base):
    __tablename__ = "console_agent_runs"
    __table_args__ = (
        UniqueConstraint("agent_id", "local_run_id", name="uq_console_agent_run"),
        Index("ix_console_agent_runs_agent_started", "agent_id", "started_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_id = Column(
        Integer,
        ForeignKey("console_agents.id", ondelete="CASCADE"),
        nullable=False,
    )
    local_run_id = Column(Integer, nullable=False)
    started_at = Column(String(60), nullable=True)
    finished_at = Column(String(60), nullable=True)
    status = Column(String(30), nullable=False, default="")
    files_transferred = Column(Integer, nullable=False, default=0)
    files_skipped = Column(Integer, nullable=False, default=0)
    files_failed = Column(Integer, nullable=False, default=0)
    bytes_transferred = Column(Integer, nullable=False, default=0)
    duration_seconds = Column(Integer, nullable=False, default=0)
    received_at = Column(DateTime, nullable=False, default=utcnow)


class AgentAlert(Base):
    __tablename__ = "console_agent_alerts"
    __table_args__ = (
        UniqueConstraint("agent_id", "local_alert_id", name="uq_console_agent_alert"),
        Index("ix_console_agent_alerts_agent_created", "agent_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_id = Column(
        Integer,
        ForeignKey("console_agents.id", ondelete="CASCADE"),
        nullable=False,
    )
    local_alert_id = Column(Integer, nullable=False)
    level = Column(String(20), nullable=False, default="info")
    title = Column(String(200), nullable=False, default="")
    created_at = Column(String(60), nullable=True)
    received_at = Column(DateTime, nullable=False, default=utcnow)
    dismissed = Column(Boolean, nullable=False, default=False)
    dismissed_by = Column(Integer, ForeignKey("console_users.id"), nullable=True)
    dismissed_at = Column(DateTime, nullable=True)


class ConsoleSetting(Base):
    __tablename__ = "console_settings"

    key = Column(String(120), primary_key=True)
    value = Column(Text, nullable=False, default="")


class AuditLog(Base):
    __tablename__ = "console_audit_log"
    __table_args__ = (
        Index("ix_console_audit_created", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    actor_user_id = Column(Integer, nullable=True)
    actor_name = Column(String(120), nullable=False, default="")
    action = Column(String(80), nullable=False)
    target = Column(String(200), nullable=False, default="")
    detail = Column(Text, nullable=False, default="")
    ip_address = Column(String(64), nullable=False, default="")


class EmailOutbox(Base):
    __tablename__ = "console_email_outbox"
    __table_args__ = (
        Index("ix_console_email_due", "status", "next_attempt_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    recipients = Column(Text, nullable=False, default="[]")
    subject = Column(String(300), nullable=False, default="")
    body = Column(Text, nullable=False, default="")
    status = Column(String(20), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=False, default=utcnow)
    last_error = Column(Text, nullable=True)
    sent_at = Column(DateTime, nullable=True)
