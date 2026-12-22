"""Category order Sattu, Chana, Flours, Staples, Misc, Seeds

Revision ID: c3f7b2e5d9a4
Revises: b2e6a1d4c8f3

Seeds moves from priority 5 to 6 and the catch-all (was "Rest", now "Misc") from 6 to 5, so every
stored choice swaps its number and keeps its meaning. Labels live in app.shipment.logic.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3f7b2e5d9a4"
down_revision: Union[str, None] = "b2e6a1d4c8f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SWAP = "update product_categories set priority = case priority when 5 then 6 when 6 then 5 else priority end"


def upgrade() -> None:
    op.get_bind().execute(sa.text(_SWAP))
    # A schema marker for deploy/update-ec2.sh's detector: a data-only migration is invisible to it,
    # and stamping this database one revision back would run the swap a second time and undo it.
    with op.batch_alter_table("product_categories") as batch:
        batch.add_column(sa.Column("order_version", sa.Integer(), nullable=False, server_default="2"))


def downgrade() -> None:
    with op.batch_alter_table("product_categories") as batch:
        batch.drop_column("order_version")
    op.get_bind().execute(sa.text(_SWAP))
