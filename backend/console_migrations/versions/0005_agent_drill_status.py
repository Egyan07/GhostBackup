"""Store restore drill status reported by agents.

Revision ID: 0005_agent_drill_status
Revises: 0004_totp_last_counter
Create Date: 2027-01-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_agent_drill_status"
down_revision = "0004_totp_last_counter"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("console_agents", sa.Column("last_drill_at", sa.String(length=60), nullable=True))
    op.add_column("console_agents", sa.Column("last_drill_status", sa.String(length=20), nullable=True))
    op.add_column(
        "console_agents",
        sa.Column("last_drill_files_checked", sa.Integer(), nullable=True),
    )
    op.add_column(
        "console_agents",
        sa.Column("last_drill_files_failed", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("console_agents", "last_drill_files_failed")
    op.drop_column("console_agents", "last_drill_files_checked")
    op.drop_column("console_agents", "last_drill_status")
    op.drop_column("console_agents", "last_drill_at")
