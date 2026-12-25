"""merge: the FBA packing planner branch and the Projections cushion branch (25 Dec 2026)

Revision ID: e7f1a3c5b9d2
Revises: d4a8c2e6f1b9, f6c0e5b8a2d7
"""
from typing import Sequence, Union

revision: str = "e7f1a3c5b9d2"
down_revision: Union[str, Sequence[str], None] = ("d4a8c2e6f1b9", "f6c0e5b8a2d7")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
