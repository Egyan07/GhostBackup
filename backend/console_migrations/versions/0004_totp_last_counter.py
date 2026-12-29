"""Track the last accepted TOTP counter for replay prevention.

Revision ID: 0004_totp_last_counter
Revises: 0003_oidc_identity
Create Date: 2026-12-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_totp_last_counter"
down_revision = "0003_oidc_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "console_users",
        sa.Column("totp_last_counter", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("console_users", "totp_last_counter")
