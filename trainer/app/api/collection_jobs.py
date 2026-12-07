"""7.4.6 데이터 재수집 (T-04).

202 + collect-NNNN을 바로 돌려주고, 받은 · 빠진 개수는 7.4.25 작업 조회의 result에 남는다.
라이선스 · 주소 검사는 작업에서 한다(빠진 항목은 장애 602).
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ok
from app.db import get_session
from app.db.models import RegJob
from app.jobs.runner import submit_job

router = APIRouter(tags=["collection-jobs"])

RAW_DIR = "raw"


class CollectionSource(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2000)
    license: str = Field(max_length=100)


class CreateCollectionJobRequest(BaseModel):
    sources: list[CollectionSource] = Field(min_length=1)


@router.post("/collection-jobs", status_code=202)
def create_collection_job(body: CreateCollectionJobRequest,
                          session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.6 데이터 재수집 (T-04)"""
    payload = {
        "sources": [{"name": s.name, "url": s.url, "license": s.license} for s in body.sources],
        "raw_root": str(get_settings().data_root / RAW_DIR),
    }
    job_id = submit_job("collect", payload)
    job = session.get(RegJob, job_id)
    return ok({"job_id": job_id, "status": job.status if job is not None else "QUEUED"})
