"""channel_sales_daily: Flipkart and website sales per ASIN and day (Portfolio all channels)

Revision ID: c7d3e9a1f2b4
Revises: b2e6a1d4c8f3
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c7d3e9a1f2b4"
down_revision: Union[str, None] = "b2e6a1d4c8f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "channel_sales_daily",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("day", sa.String(10), nullable=False),
        sa.Column("channel", sa.String(12), nullable=False),
        sa.Column("asin", sa.String(10), nullable=False),
        sa.Column("units_ordered", sa.Integer, nullable=False, server_default="0"),
        sa.Column("units_refunded", sa.Integer, nullable=False, server_default="0"),
        sa.Column("sales", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("refunded", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("fees", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("net", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("ad_spend", sa.Numeric(12, 2), nullable=True),
        sa.Column("synced_at", sa.DateTime, nullable=False),
    )
    op.create_index("idx_channel_sales_daily_key", "channel_sales_daily", ["day", "channel", "asin"], unique=True)


def downgrade() -> None:
    op.drop_index("idx_channel_sales_daily_key", table_name="channel_sales_daily")
    op.drop_table("channel_sales_daily")
