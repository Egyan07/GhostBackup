"""TOTP MFA columns for console users.

Revision ID: 0002_totp_mfa
Revises: 0001_initial
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_totp_mfa"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("console_users", sa.Column("totp_secret", sa.Text(), nullable=True))
    op.add_column(
        "console_users",
        sa.Column(
            "totp_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "console_users",
        sa.Column("totp_recovery_codes", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("console_users", "totp_recovery_codes")
    op.drop_column("console_users", "totp_enabled")
    op.drop_column("console_users", "totp_secret")
