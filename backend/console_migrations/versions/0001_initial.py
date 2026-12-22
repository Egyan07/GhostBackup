"""Initial central console schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-23
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "console_users",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("username", sa.String(length=80), nullable=False),
        sa.Column("username_key", sa.String(length=80), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False, server_default="viewer"),
        sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("username_key", name="uq_console_users_username_key"),
    )
    op.create_index("ix_console_users_username_key", "console_users", ["username_key"])

    op.create_table(
        "console_sessions",
        sa.Column("token_hash", sa.String(length=64), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("console_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_console_sessions_user_id", "console_sessions", ["user_id"])
    op.create_index("ix_console_sessions_expires_at", "console_sessions", ["expires_at"])

    op.create_table(
        "console_enrollment_codes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("console_users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("used_by_agent_id", sa.Integer(), nullable=True),
        sa.UniqueConstraint("code_hash", name="uq_console_enrollment_codes_code_hash"),
    )
    op.create_index(
        "ix_console_enrollment_codes_code_hash", "console_enrollment_codes", ["code_hash"]
    )

    op.create_table(
        "console_agents",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("name_key", sa.String(length=80), nullable=False),
        sa.Column("machine_name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("app_version", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("enrolled_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("disk_total_bytes", sa.Integer(), nullable=True),
        sa.Column("disk_free_bytes", sa.Integer(), nullable=True),
        sa.Column("encryption_enabled", sa.Boolean(), nullable=True),
        sa.Column("backups_paused", sa.Boolean(), nullable=True),
        sa.Column("alert_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_run_id", sa.Integer(), nullable=True),
        sa.Column("last_run_started_at", sa.String(length=60), nullable=True),
        sa.Column("last_run_finished_at", sa.String(length=60), nullable=True),
        sa.Column("last_run_status", sa.String(length=30), nullable=True),
        sa.Column("last_run_files_transferred", sa.Integer(), nullable=True),
        sa.Column("last_run_files_skipped", sa.Integer(), nullable=True),
        sa.Column("last_run_files_failed", sa.Integer(), nullable=True),
        sa.Column("last_run_bytes_transferred", sa.Integer(), nullable=True),
        sa.Column("last_run_duration_seconds", sa.Integer(), nullable=True),
        sa.UniqueConstraint("name_key", name="uq_console_agents_name_key"),
        sa.UniqueConstraint("token_hash", name="uq_console_agents_token_hash"),
    )
    op.create_index("ix_console_agents_name_key", "console_agents", ["name_key"])
    op.create_index("ix_console_agents_token_hash", "console_agents", ["token_hash"])
    op.create_index("ix_console_agents_last_seen_at", "console_agents", ["last_seen_at"])

    op.create_table(
        "console_agent_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey("console_agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("local_run_id", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.String(length=60), nullable=True),
        sa.Column("finished_at", sa.String(length=60), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False, server_default=""),
        sa.Column("files_transferred", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("bytes_transferred", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("agent_id", "local_run_id", name="uq_console_agent_run"),
    )
    op.create_index(
        "ix_console_agent_runs_agent_started",
        "console_agent_runs",
        ["agent_id", "started_at"],
    )

    op.create_table(
        "console_agent_alerts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey("console_agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("local_alert_id", sa.Integer(), nullable=False),
        sa.Column("level", sa.String(length=20), nullable=False, server_default="info"),
        sa.Column("title", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("created_at", sa.String(length=60), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("dismissed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("dismissed_by", sa.Integer(), sa.ForeignKey("console_users.id"), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("agent_id", "local_alert_id", name="uq_console_agent_alert"),
    )
    op.create_index(
        "ix_console_agent_alerts_agent_created",
        "console_agent_alerts",
        ["agent_id", "created_at"],
    )

    op.create_table(
        "console_settings",
        sa.Column("key", sa.String(length=120), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False, server_default=""),
    )

    op.create_table(
        "console_audit_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("actor_name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("target", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("ip_address", sa.String(length=64), nullable=False, server_default=""),
    )
    op.create_index("ix_console_audit_created", "console_audit_log", ["created_at"])

    op.create_table(
        "console_email_outbox",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("recipients", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("subject", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "ix_console_email_due", "console_email_outbox", ["status", "next_attempt_at"]
    )


def downgrade() -> None:
    op.drop_table("console_email_outbox")
    op.drop_table("console_audit_log")
    op.drop_table("console_settings")
    op.drop_table("console_agent_alerts")
    op.drop_table("console_agent_runs")
    op.drop_table("console_agents")
    op.drop_table("console_enrollment_codes")
    op.drop_table("console_sessions")
    op.drop_table("console_users")
