"""family_merge: put a split child ASIN back into its product family

Revision ID: a1d5f0c3b7e2
Revises: a1c5e8f20b74

Seeded with the Chana Sattu 1 kg and 1.5 kg, split out of B0DR322QYG on 15 Dec 2026.
"""
from datetime import datetime
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1d5f0c3b7e2"
down_revision: Union[str, None] = "a1c5e8f20b74"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEED = (("B0DK1LJ3N3", "B0DR322QYG"), ("B0CWGY2LCP", "B0DR322QYG"))


def upgrade() -> None:
    table = op.create_table(
        "family_merge",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("child_asin", sa.String(10), nullable=False),
        sa.Column("family_parent_asin", sa.String(10), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_at", sa.DateTime()),
        sa.Column("created_by", sa.String(40)),
    )
    op.create_index("idx_family_merge_child", "family_merge", ["child_asin"], unique=True)
    op.bulk_insert(table, [
        {"child_asin": c, "family_parent_asin": p, "note": "Chana Sattu split, 15 Dec 2026",
         "created_at": datetime(2026, 12, 21), "created_by": "migration"} for c, p in SEED])


def downgrade() -> None:
    op.drop_index("idx_family_merge_child", table_name="family_merge")
    op.drop_table("family_merge")
