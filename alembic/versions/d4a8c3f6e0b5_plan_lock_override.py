"""plan_lock_override: the owner's emergency unlock of the 9 am-7 pm plan lock

Revision ID: d4a8c3f6e0b5
Revises: c3f7b2e5d9a4
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4a8c3f6e0b5"
down_revision: Union[str, None] = "c3f7b2e5d9a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "plan_lock_override",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ends_at", sa.DateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("started_by", sa.String(40)),
        sa.Column("ended_at", sa.DateTime()),
    )


def downgrade() -> None:
    op.drop_table("plan_lock_override")
