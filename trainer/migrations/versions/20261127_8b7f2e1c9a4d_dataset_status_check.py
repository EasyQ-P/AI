"""dataset status check

Revision ID: 8b7f2e1c9a4d
Revises: 4d5f3a7aaa3d
Create Date: 2026-11-27
"""

from collections.abc import Sequence
from typing import Optional, Union

from alembic import op

revision: str = "8b7f2e1c9a4d"
down_revision: Optional[str] = "4d5f3a7aaa3d"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    with op.batch_alter_table("reg_datasets") as batch_op:
        batch_op.create_check_constraint(
            op.f("ck_reg_datasets_status"),
            "status IN ('READY', 'ARCHIVED')",
        )


def downgrade() -> None:
    with op.batch_alter_table("reg_datasets") as batch_op:
        batch_op.drop_constraint(op.f("ck_reg_datasets_status"), type_="check")
