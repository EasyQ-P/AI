"""7.4.15 fp16 변환 (T-11).

학습 작업(SUCCEEDED, 체크포인트 있음)의 fp32 체크포인트를 fp16으로 바꾸고 GPU 추론 시간 p95를 잰다.
202 + export-NNNN을 바로 돌려주고, 결과(model_uri · latency_p95_ms)는 7.4.25 작업 조회의 result에 남는다.
"""

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, ok
from app.db import get_session
from app.db.models import RegJob
from app.jobs.runner import submit_job

router = APIRouter(tags=["export-jobs"])

EXPORTS_DIR = "exports"


class CreateExportJobRequest(BaseModel):
    train_job_id: str = Field(min_length=1, max_length=20)
    precision: Literal["fp16"] = "fp16"


def train_checkpoint(session: Session, train_job_id: str) -> str:
    """끝난 학습 작업의 체크포인트 경로. 작업이 없거나 아직 체크포인트가 없으면 613."""
    job = session.get(RegJob, train_job_id)
    if job is None or job.type != "train":
        raise TrainerError(Code.NOT_FOUND, f"train job not found: {train_job_id}")
    if job.status != "SUCCEEDED" or not job.checkpoint_uri or not Path(job.checkpoint_uri).is_dir():
        raise TrainerError(Code.NOT_FOUND, f"train job has no checkpoint: {train_job_id} ({job.status})")
    return job.checkpoint_uri


@router.post("/export-jobs", status_code=202)
def create_export_job(body: CreateExportJobRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.15 fp16 변환 (T-11)"""
    checkpoint = train_checkpoint(session, body.train_job_id)
    payload = {
        "train_job_id": body.train_job_id,
        "checkpoint_dir": checkpoint,
        "exports_root": str(get_settings().data_root / EXPORTS_DIR),
    }
    job_id = submit_job("export", payload)
    job = session.get(RegJob, job_id)
    return ok({"job_id": job_id, "status": job.status if job is not None else "QUEUED"})
