"""Add configured specific invite code

Revision ID: 20261207_02
Revises: 20261207_01
"""

import sqlalchemy as sa
from alembic import op


revision = "20261207_02"
down_revision = "20261207_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns("server_configurations")
    }
    if "required_invite_code" not in columns:
        op.add_column(
            "server_configurations",
            sa.Column("required_invite_code", sa.String(length=100), nullable=True),
        )


def downgrade() -> None:
    columns = {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns("server_configurations")
    }
    if "required_invite_code" in columns:
        op.drop_column("server_configurations", "required_invite_code")
