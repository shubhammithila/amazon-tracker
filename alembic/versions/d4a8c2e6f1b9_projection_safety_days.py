"""projection_row.safety_days: FBA safety days per product (Projections cushion, 25 Dec 2026)

Revision ID: d4a8c2e6f1b9
Revises: c7d3e9a1f2b4
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4a8c2e6f1b9"
down_revision: Union[str, None] = "c7d3e9a1f2b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # NULL = the default of 7 days, so no backfill is needed.
    with op.batch_alter_table("projection_row") as batch:
        batch.add_column(sa.Column("safety_days", sa.Integer, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("projection_row") as batch:
        batch.drop_column("safety_days")
