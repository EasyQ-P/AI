"""7.4.7~7.4.11 학습 · 학습 파라미터 (T-05~T-08).

- 학습은 작업 실행기로 별도 프로세스에서 돈다(modules.train.job). API는 202 + job_id만 바로 돌려준다.
- auto_pipeline(기본 true): 같은 작업 번호로 학습 → fp16 변환 → 평가를 작업 프로세스가 잇고(modules.train.pipeline),
  등록 조건 확인 → 등록 → 서빙 버전과 비교는 작업이 끝난 뒤 API 프로세스가 한다(app.jobs.finalize:finalize_train).
  변환 · 평가 번호는 제출 때 정하고, 평가 베이스라인은 7.4.12와 같은 재사용 규칙을 쓴다(없는 ①③은 미달 → HELD).
  시험셋 없는 데이터셋(test_set_version = null)은 평가 · 등록을 할 수 없어 auto_pipeline = true를 603으로 거절한다
  (design-changes 9번).
- 기본 학습 파라미터는 reg_train_configs에 이력으로 쌓고, is_default = true인 마지막 행이 현재 값이다.
  한 번도 저장하지 않았으면 modules.train.DEFAULT_CONFIG(ch04 4.3 초기값)를 쓴다.
"""

from pathlib import Path
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.evaluations import DEFAULT_MAX_FPR, baseline_spec, dataset_eval_payload
from app.api.export_jobs import EXPORTS_DIR
from app.core.config import get_settings
from app.core.errors import Code, TrainerError, ok
from app.core.timefmt import to_kst_iso
from app.db import get_session
from app.db.models import RegDataset, RegFault, RegJob, RegTrainConfig
from app.jobs.runner import JobRunner, cancel_job, submit_job
from modules.train import config_errors, merge_config

router = APIRouter(tags=["train-jobs"])

CHECKPOINTS_DIR = "checkpoints"


class CreateTrainJobRequest(BaseModel):
    dataset_version: str = Field(min_length=1, max_length=20)
    config_override: dict[str, Any] = Field(default_factory=dict)
    init_from: Optional[str] = Field(default=None, min_length=1)
    memo: Optional[str] = Field(default=None, max_length=1000)
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    auto_pipeline: bool = True


class UpdateTrainConfigRequest(BaseModel):
    config: dict[str, Any]


def _default_row(session: Session) -> Optional[RegTrainConfig]:
    return session.scalar(
        select(RegTrainConfig).where(RegTrainConfig.is_default.is_(True)).order_by(RegTrainConfig.config_id.desc())
    )


def _current_default(session: Session) -> dict:
    row = _default_row(session)
    return merge_config(row.config if row is not None else {}, {})


def _check_config(config: dict) -> None:
    errors = config_errors(config)
    if errors:
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "config out of range: " + "; ".join(errors),
                           {"errors": errors})


def _resolve_init_from(init_from: Optional[str]) -> Optional[str]:
    """이어 학습할 시작 가중치. DATA_ROOT 안의 있는 폴더만 받는다(AI 담당자 전용)."""
    if init_from is None:
        return None
    data_root = get_settings().data_root.resolve()
    try:
        path = Path(init_from).resolve()
        path.relative_to(data_root)
    except (OSError, ValueError):
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "init_from must be a directory inside DATA_ROOT") from None
    if not path.is_dir():
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "init_from is not a directory")
    return str(path)


@router.post("/train-jobs", status_code=202)
def create_train_job(body: CreateTrainJobRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.7 학습 · 재학습 (T-05)"""
    if body.request_id is not None:
        existing = session.scalar(select(RegJob).where(RegJob.request_id == body.request_id))
        if existing is not None:
            return ok({"job_id": existing.job_id, "status": existing.status})

    dataset = session.get(RegDataset, body.dataset_version)
    if dataset is None:
        raise TrainerError(Code.NOT_FOUND, f"dataset not found: {body.dataset_version}")
    if dataset.status != "READY":
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, f"dataset is {dataset.status}: {body.dataset_version}")
    _check_config(body.config_override)
    config = merge_config(_current_default(session), body.config_override)
    _check_config(config)
    init_from = _resolve_init_from(body.init_from)
    if body.auto_pipeline and dataset.test_set_version is None:
        raise TrainerError(Code.PARAM_OUT_OF_RANGE,
                           "dataset has no test set: only auto_pipeline=false is allowed")

    payload = {
        "dataset_version": dataset.dataset_version,
        "dataset_dir": dataset.storage_uri,
        "checkpoints_root": str(get_settings().data_root / CHECKPOINTS_DIR),
        "config": config,
        "init_from": init_from,
        "memo": body.memo,
        "auto_pipeline": body.auto_pipeline,
    }
    on_create = None
    if body.auto_pipeline:
        payload["pipeline"] = {
            "memo": body.memo,
            "export": {"exports_root": str(get_settings().data_root / EXPORTS_DIR)},
            "eval": {**dataset_eval_payload(dataset, DEFAULT_MAX_FPR),
                     "baselines": baseline_spec(session, dataset, config["base_model"])},
        }

        def on_create(job_session: Session, job_id: str) -> None:
            # 변환 · 평가 번호를 미리 정한다. 실행기 잠금 안이고, 이 작업이 끝날 때까지 다른 GPU 작업(변환 · 평가)은
            # 609로 막히므로 같은 번호가 다른 작업에 가지 않는다. 행은 작업이 끝난 뒤 마무리(finalize_train)가 만든다
            payload["pipeline"]["export_job_id"] = JobRunner.next_job_id(job_session, "export")
            payload["pipeline"]["evaluation_id"] = JobRunner.next_job_id(job_session, "eval")

    job_id = submit_job("train", payload, body.request_id, on_create)
    job = session.get(RegJob, job_id)
    if job is not None:
        session.refresh(job)
    return ok({"job_id": job_id, "status": job.status if job is not None else "QUEUED"})


def _train_job(session: Session, job_id: str) -> RegJob:
    job = session.get(RegJob, job_id)
    if job is None or job.type != "train":
        raise TrainerError(Code.NOT_FOUND, f"train job not found: {job_id}")
    return job


@router.get("/train-jobs/{job_id}")
def get_train_job(job_id: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.8 학습 진행 · 학습 곡선 (T-06)"""
    job = _train_job(session, job_id)
    error_code = None
    if job.fault_id is not None:
        fault = session.get(RegFault, job.fault_id)
        error_code = fault.code if fault is not None else None
    result = job.result or {}
    return ok({
        "job_id": job.job_id,
        "status": job.status,
        "stage": job.stage,
        "hold_reason": job.hold_reason,
        "progress": job.progress,
        "curve": job.curve or [],
        "best_epoch": job.best_epoch,
        "checkpoint_uri": job.checkpoint_uri,
        "config": job.config,
        "export_job_id": job.export_job_id,
        "evaluation_id": job.evaluation_id,
        "model_version": job.model_version,
        "metrics": result.get("metrics"),
        "deployable": result.get("deployable"),
        "error_code": error_code,
        "created_at": to_kst_iso(job.created_at),
        "finished_at": to_kst_iso(job.finished_at),
    })


@router.delete("/train-jobs/{job_id}")
def cancel_train_job(job_id: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.9 학습 중단 (T-07). 현재 스텝을 마치고 멈춘다. 실제 상태는 7.4.8로 확인한다."""
    _train_job(session, job_id)
    cancel_job(job_id)
    return ok({"job_id": job_id, "status": "CANCELLED"}, "cancel requested: stops after the current step")


@router.get("/train-configs/default")
def get_default_train_config(session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.10 기본 학습 파라미터 조회 (T-08)"""
    row = _default_row(session)
    return ok({
        "config": merge_config(row.config if row is not None else {}, {}),
        "updated_at": to_kst_iso(row.created_at) if row is not None else None,
    })


@router.put("/train-configs/default")
def update_default_train_config(
    body: UpdateTrainConfigRequest, session: Annotated[Session, Depends(get_session)]
) -> dict:
    """7.4.11 기본 학습 파라미터 수정 (T-08). 보낸 키만 바꾸고, 이전 값은 이력으로 남긴다."""
    _check_config(body.config)
    config = merge_config(_current_default(session), body.config)
    _check_config(config)
    session.execute(update(RegTrainConfig).where(RegTrainConfig.is_default.is_(True)).values(is_default=False))
    row = RegTrainConfig(config=config, is_default=True)
    session.add(row)
    session.commit()
    return ok({"config": config, "updated_at": to_kst_iso(row.created_at)})

