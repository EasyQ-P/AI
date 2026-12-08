"""evaluation optional test set

Revision ID: c3a91e5f0b27
Revises: 8b7f2e1c9a4d
Create Date: 2026-11-30

- reg_evaluations.test_set_version은 검증셋만 평가한 경우 null을 허용한다(design-changes 15번).
  시험셋 없이는 fp16 하락 · τ까지만 재고, 그 평가로는 등록(7.4.16)하지 않는다.
"""

from collections.abc import Sequence
from typing import Optional, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3a91e5f0b27"
down_revision: Optional[str] = "8b7f2e1c9a4d"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    with op.batch_alter_table("reg_evaluations") as batch_op:
        batch_op.alter_column("test_set_version", existing_type=sa.String(length=20), nullable=True)


def downgrade() -> None:
    # 시험셋 없는 평가가 남아 있으면 되돌릴 수 없다(NOT NULL 위반)
    with op.batch_alter_table("reg_evaluations") as batch_op:
        batch_op.alter_column("test_set_version", existing_type=sa.String(length=20), nullable=False)
