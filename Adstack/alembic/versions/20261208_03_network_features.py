"""Add badges, Plus ad delivery, blacklists, and reports

Revision ID: 20261208_03
Revises: 20261207_02
"""

from alembic import op
from sqlalchemy import inspect
from app.models import AdDelivery, AdReport, Badge, MessageBlacklist, ScheduledAdvertisement


revision = "20261208_03"
down_revision = "20261207_02"
branch_labels = None
depends_on = None

NEW_TABLES = (
    Badge.__table__,
    ScheduledAdvertisement.__table__,
    AdDelivery.__table__,
    MessageBlacklist.__table__,
    AdReport.__table__,
)


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    for table in NEW_TABLES:
        if table.name not in existing:
            table.create(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    for table in reversed(NEW_TABLES):
        if table.name in existing:
            table.drop(bind=bind)
