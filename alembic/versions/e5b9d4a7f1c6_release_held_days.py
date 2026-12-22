"""Remove the carton/unit hold rule: release every held day

Revision ID: e5b9d4a7f1c6
Revises: d4a8c3f6e0b5

The owner removed the hold rule on 21 Dec 2026 (the plan is daily now, small days are normal).
Days still `held` become `submitted` and keep their hold_reason for the record; the new
`released_from_hold` flag marks them, and is also the schema marker deploy/update-ec2.sh needs.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5b9d4a7f1c6"
down_revision: Union[str, None] = "d4a8c3f6e0b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("shipment_packing_days") as batch:
        batch.add_column(sa.Column("released_from_hold", sa.Boolean(), nullable=False, server_default="0"))
    op.get_bind().execute(sa.text(
        "update shipment_packing_days set status = 'submitted', released_from_hold = 1 where status = 'held'"
    ))


def downgrade() -> None:
    op.get_bind().execute(sa.text(
        "update shipment_packing_days set status = 'held' where released_from_hold = 1"
    ))
    with op.batch_alter_table("shipment_packing_days") as batch:
        batch.drop_column("released_from_hold")
