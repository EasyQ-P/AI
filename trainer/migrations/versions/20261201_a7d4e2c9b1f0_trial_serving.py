"""trial serving

Revision ID: a7d4e2c9b1f0
Revises: c3a91e5f0b27
Create Date: 2026-12-01

- 시험셋이 준비되기 전에는 검증셋 평가의 τ로 fp16 변환본을 팀 시험용으로만 서빙한다.
- id=1인 행 하나만 두며, 정식 배포 이력이 있으면 서빙 선택에서 이 설정보다 우선한다.
"""

from collections.abc import Sequence
from typing import Optional, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7d4e2c9b1f0"
down_revision: Optional[str] = "c3a91e5f0b27"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    op.create_table(
        "reg_trial_serving",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("export_job_id", sa.String(length=20), nullable=False),
        sa.Column("evaluation_id", sa.String(length=20), nullable=False),
        sa.Column("model_dir", sa.Text(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_reg_trial_serving_singleton_id")),
        sa.CheckConstraint(
            "threshold >= 0 AND threshold <= 1",
            name=op.f("ck_reg_trial_serving_threshold_range"),
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_id"],
            ["reg_evaluations.evaluation_id"],
            name=op.f("fk_reg_trial_serving_evaluation_id_reg_evaluations"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reg_trial_serving")),
    )


def downgrade() -> None:
    op.drop_table("reg_trial_serving")
