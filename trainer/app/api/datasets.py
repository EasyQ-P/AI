"""7.4.2~7.4.5 데이터셋 (T-01~T-03)."""

import threading
from pathlib import Path
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, ok
from app.core.timefmt import to_kst_iso
from app.core.trainlog import log_event
from app.db import get_session
from app.db.models import RegDataset, RegMergeRequest, RegTestSet
from modules.dataset import (
    DATASET_FILES,
    MergeItemError,
    merge_labels,
    register_validated_dataset,
    validate_dataset,
)
from modules.fault import record_fault

router = APIRouter(tags=["datasets"])


class RegisterDatasetRequest(BaseModel):
    source_dir: str = Field(min_length=1)
    script_version: str = Field(min_length=1, max_length=100)
    retrieval_config_version: str = Field(min_length=1, max_length=20)
    change_note: str = Field(min_length=1)


def _dataset_error(session: Session, file_name: str, line: int, reason: str) -> TrainerError:
    error = {"file": file_name, "line": line, "reason": reason}
    record_fault(
        int(Code.DATASET_INVALID),
        "dataset",
        None,
        f"dataset validation failed: {file_name}:{line} ({reason})",
        session=session,
    )
    return TrainerError(Code.DATASET_INVALID, "dataset validation failed", {"errors": [error]})


@router.post("/datasets")
def register_dataset(
    body: RegisterDatasetRequest,
    session: Annotated[Session, Depends(get_session)],
) -> dict:
    """7.4.2 데이터셋 버전 등록 (T-01)"""
    upload_root = (get_settings().data_root / "upload").resolve()
    try:
        source_dir = Path(body.source_dir).resolve()
        source_dir.relative_to(upload_root)
    except (OSError, ValueError):
        raise _dataset_error(session, "source_dir", 0, "source_dir must be inside DATA_ROOT/upload") from None
    if not source_dir.is_dir():
        raise _dataset_error(session, "source_dir", 0, "source_dir is not a directory")
    for file_name in DATASET_FILES:
        path = source_dir / file_name
        if not path.exists():
            continue
        try:
            path.resolve().relative_to(source_dir)
        except (OSError, ValueError):
            raise _dataset_error(session, file_name, 0, "file must be inside source_dir") from None

    report = validate_dataset(source_dir)
    if report.errors:
        errors = [error.as_dict() for error in report.errors]
        record_fault(
            int(Code.DATASET_INVALID),
            "dataset",
            None,
            f"dataset validation failed: {len(errors)} error(s)",
            session=session,
        )
        raise TrainerError(Code.DATASET_INVALID, "dataset validation failed", {"errors": errors})

    result = register_validated_dataset(
        session,
        source_dir,
        report,
        body.script_version,
        body.retrieval_config_version,
        body.change_note,
    )
    return ok({
        "dataset_version": result.dataset_version,
        "validation_set_version": result.validation_set_version,
        "test_set_version": result.test_set_version,
        "eval_slide_version": result.eval_slide_version,
        "contains_aihub": result.contains_aihub,
        "storage_uri": result.storage_uri,
        "statistics": result.statistics,
        "courses_by_split": result.courses_by_split,
        "gold_in_candidates_rate": result.gold_in_candidates_rate,
        "errors": [],
    })


@router.get("/datasets")
def list_datasets(
    session: Annotated[Session, Depends(get_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict:
    """7.4.3 데이터셋 버전 목록 (T-02)"""
    total_count = session.scalar(select(func.count()).select_from(RegDataset)) or 0
    rows = session.execute(
        select(RegDataset, RegTestSet.test_use_count)
        .outerjoin(RegTestSet, RegDataset.test_set_version == RegTestSet.test_set_version)
        .order_by(RegDataset.created_at.desc(), RegDataset.dataset_version.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    datasets = [
        {
            "dataset_version": dataset.dataset_version,
            "parent_version": dataset.parent_version,
            "status": dataset.status,
            "contains_aihub": dataset.contains_aihub,
            "statistics": dataset.statistics,
            "script_version": dataset.script_version,
            "retrieval_config_version": dataset.retrieval_config_version,
            "test_set_version": dataset.test_set_version,
            "test_use_count": test_use_count,
            "change_note": dataset.change_note,
            "created_at": to_kst_iso(dataset.created_at),
        }
        for dataset, test_use_count in rows
    ]
    return ok({"datasets": datasets, "total_count": total_count})


@router.get("/datasets/{dataset_version}")
def get_dataset(dataset_version: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.4 데이터셋 상세 (T-02)"""
    row = session.execute(
        select(RegDataset, RegTestSet.test_use_count)
        .outerjoin(RegTestSet, RegDataset.test_set_version == RegTestSet.test_set_version)
        .where(RegDataset.dataset_version == dataset_version)
    ).first()
    if row is None:
        raise TrainerError(Code.NOT_FOUND, f"dataset not found: {dataset_version}")
    dataset, test_use_count = row
    return ok({
        "dataset_version": dataset.dataset_version,
        "statistics": dataset.statistics,
        "courses_by_split": dataset.courses_by_split,
        "gold_in_candidates_rate": dataset.gold_in_candidates_rate,
        "validation_set_version": dataset.validation_set_version,
        "test_set_version": dataset.test_set_version,
        "eval_slide_version": dataset.eval_slide_version,
        "test_use_count": test_use_count,
        "contains_aihub": dataset.contains_aihub,
        "script_version": dataset.script_version,
        "retrieval_config_version": dataset.retrieval_config_version,
        "change_note": dataset.change_note,
        "storage_uri": dataset.storage_uri,
    })


class MergeLabelsRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    # 항목 형식은 병합 모듈이 검사한다(601, 몇 번째 항목인지 함께)
    items: list[dict[str, Any]] = Field(max_length=10000)
    description: Optional[str] = Field(default=None, max_length=1000)


@router.post("/datasets/{dataset_version}/reviewed-labels")
def merge_reviewed_labels(
    dataset_version: str, body: MergeLabelsRequest, session: Annotated[Session, Depends(get_session)]
) -> dict:
    """7.4.5 검수 라벨 병합 (T-03). 기준 버전의 학습셋에만 더한 새 버전(design-changes 21번)."""
    # 같은 요청의 재시도가 겹쳐도 같은 ds-vN을 두 번 고르지 않게 병합은 한 번에 하나(API 프로세스 하나)
    with _merge_lock:
        return _merge_reviewed_labels(dataset_version, body, session)


_merge_lock = threading.Lock()


def _merge_reviewed_labels(dataset_version: str, body: MergeLabelsRequest, session: Session) -> dict:
    previous = session.get(RegMergeRequest, body.request_id)
    if previous is not None and previous.base_version != dataset_version:
        raise TrainerError(Code.PARAM_OUT_OF_RANGE,
                           f"request_id {body.request_id} was used for {previous.base_version}")
    if previous is None:
        base = session.get(RegDataset, dataset_version)
        if base is None:
            raise TrainerError(Code.NOT_FOUND, f"dataset not found: {dataset_version}")
        if base.status != "READY":
            raise TrainerError(Code.PARAM_OUT_OF_RANGE, f"dataset is {base.status}: {dataset_version}")
    try:
        result = merge_labels(dataset_version, body.items, body.request_id, session=session,
                              description=body.description)
    except MergeItemError as exc:
        error = {"file": "items", "line": exc.index, "reason": exc.reason}
        record_fault(int(Code.DATASET_INVALID), "dataset", None, f"merge rejected: items[{exc.index}] ({exc.reason})",
                     session=session)
        raise TrainerError(Code.DATASET_INVALID, "reviewed labels are invalid", {"errors": [error]}) from None
    if previous is None:
        log_event("dataset.merged", "reviewed labels merged",
                  meta={"base_version": dataset_version, "items": len(body.items), **result.as_dict()})
    return ok(result.as_dict())
