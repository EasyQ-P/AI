"""dataset status check, optional test set

Revision ID: 8b7f2e1c9a4d
Revises: 4d5f3a7aaa3d
Create Date: 2026-11-27

- reg_datasets.status는 READY · ARCHIVED만 허용한다(PROGRESS 3b C6).
- reg_datasets.test_set_version은 시험셋 없이 등록할 수 있게 null을 허용한다(design-changes 9번).
"""

from collections.abc import Sequence
from typing import Optional, Union

import sqlalchemy as sa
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
        batch_op.alter_column("test_set_version", existing_type=sa.String(length=20), nullable=True)


def downgrade() -> None:
    # 시험셋 없는 데이터셋이 남아 있으면 되돌릴 수 없다(NOT NULL 위반)
    with op.batch_alter_table("reg_datasets") as batch_op:
        batch_op.alter_column("test_set_version", existing_type=sa.String(length=20), nullable=False)
        batch_op.drop_constraint(op.f("ck_reg_datasets_status"), type_="check")
