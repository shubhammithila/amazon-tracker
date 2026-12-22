"""projection_row.stock_markup: markup is set per product

Revision ID: b2e6a1d4c8f3
Revises: a1d5f0c3b7e2

Every stored row starts at the account-wide markup in force (portfolio_settings
"projection_blend".stock_markup, default 1.5), so no product's Ideal FBA moves on deploy.
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b2e6a1d4c8f3"
down_revision: Union[str, None] = "a1d5f0c3b7e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("projection_row") as batch:
        batch.add_column(sa.Column("stock_markup", sa.Numeric(3, 1), nullable=True))
    conn = op.get_bind()
    raw = conn.execute(sa.text("select value_json from portfolio_settings where name = 'projection_blend'")).scalar()
    markup = 1.5
    try:
        value = float((json.loads(raw) if raw else {}).get("stock_markup", 1.5))
        if 1.0 <= value <= 5.0:
            markup = value
    except (TypeError, ValueError):
        pass
    conn.execute(sa.text("update projection_row set stock_markup = :m"), {"m": markup})


def downgrade() -> None:
    with op.batch_alter_table("projection_row") as batch:
        batch.drop_column("stock_markup")
