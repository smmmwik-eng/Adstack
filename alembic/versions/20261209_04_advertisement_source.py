"""Store source message IDs for network moderation actions.

Revision ID: 20261209_04
Revises: 20261208_03
"""

from alembic import op
import sqlalchemy as sa


revision = "20261209_04"
down_revision = "20261208_03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "advertisements",
        sa.Column("channel_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "advertisements",
        sa.Column("message_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("advertisements", "message_id")
    op.drop_column("advertisements", "channel_id")
