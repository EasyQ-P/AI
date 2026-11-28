"""7.4.28 평가용 교안 조각 목록 (T-22)."""

import re
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ok
from app.db import get_session
from app.db.models import RegDataset, RegEvalSlideChunk

router = APIRouter(tags=["eval-slide-chunks"])


@router.get("/eval-slide-chunks")
def list_eval_slide_chunks(
    session: Annotated[Session, Depends(get_session)],
    since_version: Annotated[Optional[str], Query()] = None,
) -> dict:
    """7.4.28 평가용 교안 조각 목록 (T-22)"""
    versions = list(session.scalars(select(RegEvalSlideChunk.eval_slide_version).distinct()))

    def version_key(version: str) -> tuple:
        match = re.fullmatch(r"es-v(\d+)", version)
        return (int(match.group(1)), version) if match else (0, version)

    latest_dataset = session.scalars(
        select(RegDataset).order_by(RegDataset.created_at.desc(), RegDataset.dataset_version.desc())
    ).first()
    latest = latest_dataset.eval_slide_version if latest_dataset is not None else None
    if latest is None and versions:
        latest = max(versions, key=version_key)
    chunks = []
    if latest is not None and since_version != latest:
        rows = session.scalars(
            select(RegEvalSlideChunk)
            .where(RegEvalSlideChunk.eval_slide_version == latest)
            .order_by(RegEvalSlideChunk.chunk_key)
        ).all()
        chunks = [
            {
                "chunk_key": row.chunk_key,
                "course_id": row.course_id,
                "page_no": row.page_no,
                "text": row.text,
            }
            for row in rows
        ]
    return ok({
        "eval_slide_version": latest,
        "match_rule": {"ngram": 5, "chunk_overlap": 0.8, "session_ratio": 0.3},
        "chunks": chunks,
    })
