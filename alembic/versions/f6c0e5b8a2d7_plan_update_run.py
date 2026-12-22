"""Nightly FBA plan update: run record, force-include list, per-row plan figures

Revision ID: f6c0e5b8a2d7
Revises: e5b9d4a7f1c6
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6c0e5b8a2d7"
down_revision: Union[str, None] = "e5b9d4a7f1c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ITEM_COLUMNS = (
    ("target_units", sa.Integer()), ("have_units", sa.Integer()), ("share", sa.Numeric(6, 4)),
    ("plan_reason", sa.String(20)), ("cover_days", sa.Numeric(7, 1)),
    ("updated_at", sa.DateTime()), ("updated_by", sa.String(20)),
)


def upgrade() -> None:
    op.create_table(
        "plan_update_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime()),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("stock_refresh_id", sa.Integer()),
        sa.Column("rows_changed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_before", sa.Integer()),
        sa.Column("total_after", sa.Integer()),
        sa.Column("dry", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("source", sa.String(10), nullable=False, server_default="nightly"),
        sa.Column("forced", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.create_table(
        "plan_force_include",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("asin", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(40)),
    )
    op.create_index("idx_plan_force_include_asin", "plan_force_include", ["asin"], unique=True)
    with op.batch_alter_table("shipment_plan_items") as batch:
        for name, type_ in _ITEM_COLUMNS:
            batch.add_column(sa.Column(name, type_))
        batch.add_column(sa.Column("urgent", sa.Boolean(), nullable=False, server_default="0"))
    with op.batch_alter_table("shipment_packing_days") as batch:
        batch.add_column(sa.Column("shipment_confirmed_at", sa.DateTime()))


def downgrade() -> None:
    with op.batch_alter_table("shipment_packing_days") as batch:
        batch.drop_column("shipment_confirmed_at")
    with op.batch_alter_table("shipment_plan_items") as batch:
        batch.drop_column("urgent")
        for name, _ in reversed(_ITEM_COLUMNS):
            batch.drop_column(name)
    op.drop_index("idx_plan_force_include_asin", table_name="plan_force_include")
    op.drop_table("plan_force_include")
    op.drop_table("plan_update_run")
