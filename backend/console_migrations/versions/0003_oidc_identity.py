"""OIDC identity columns for console users.

Revision ID: 0003_oidc_identity
Revises: 0002_totp_mfa
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_oidc_identity"
down_revision = "0002_totp_mfa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("console_users", sa.Column("oidc_issuer", sa.Text(), nullable=True))
    op.add_column("console_users", sa.Column("oidc_subject", sa.Text(), nullable=True))
    op.create_index(
        "uq_console_users_oidc",
        "console_users",
        ["oidc_issuer", "oidc_subject"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_console_users_oidc", table_name="console_users")
    op.drop_column("console_users", "oidc_subject")
    op.drop_column("console_users", "oidc_issuer")
