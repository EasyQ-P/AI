"""7.4.16~7.4.20 모델 버전 (T-12, T-15, T-16).

- 7.4.17 · 7.4.18: worker가 1시간마다(API-60 동기화) 부른다. 목록에 없는 버전은 서비스가 DELETED로 바꾸므로
  status를 주지 않으면 DELETED 버전까지 모두 돌려준다. 지표는 등록 때 만든 manifest(7.4.16)에서 읽고,
  없으면 그 평가(reg_evaluations)에서 읽는다.
- 7.4.19: 메모만 바꾼다(삭제된 버전도 기록이므로 허용).
- 7.4.20: 현재 서빙 버전과 직전 서빙 버전은 610. 레지스트리 행(지표 기록)은 남기고 status = DELETED,
  모델 패키지 폴더는 DATA_ROOT/models 안에 있을 때만 지운다.
- 7.4.16 등록은 시험셋 평가가 있어야 해서 아직 뼈대(600)다(PROGRESS 단계 6 C).
"""

import logging
import shutil
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, not_implemented, ok
from app.core.timefmt import to_kst_iso
from app.db import get_session
from app.db.models import RegDeployment, RegEvaluation, RegJob, RegModel
from app.serving import latest_deployment

logger = logging.getLogger(__name__)

router = APIRouter(tags=["models"])

MODELS_DIR = "models"
METRIC_KEYS = ("roc_auc", "false_answer_rate", "tpr", "precision_auc_drop", "latency_p95_ms")


class UpdateMemoRequest(BaseModel):
    memo: Optional[str] = Field(default=None, max_length=500)


def _get_model(session: Session, model_version: str) -> RegModel:
    model = session.get(RegModel, model_version)
    if model is None:
        raise TrainerError(Code.NOT_FOUND, f"model not found: {model_version}")
    return model


def _serving_version(deployment: Optional[RegDeployment]) -> Optional[str]:
    if deployment is None or deployment.mode != "CUSTOM":
        return None
    return deployment.serving_version


def _metrics(model: RegModel, evaluation: Optional[RegEvaluation]) -> dict:
    """manifest.metrics를 먼저 보고, 없는 값은 평가 결과에서 채운다."""
    manifest = model.manifest if isinstance(model.manifest, dict) else {}
    from_manifest = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    from_eval = evaluation.metrics if evaluation is not None and isinstance(evaluation.metrics, dict) else {}
    return {key: from_manifest.get(key, from_eval.get(key)) for key in METRIC_KEYS}


def _test_set_version(model: RegModel, evaluation: Optional[RegEvaluation]) -> Optional[str]:
    manifest = model.manifest if isinstance(model.manifest, dict) else {}
    if manifest.get("test_set_version"):
        return manifest["test_set_version"]
    return evaluation.test_set_version if evaluation is not None else None


def _train_curve(session: Session, model: RegModel, evaluation: Optional[RegEvaluation]) -> list:
    """학습 곡선: 평가 대상 변환 작업 → 그 학습 작업의 curve. 자동 연결 학습이면 model_version이 같은 학습 작업."""
    train_job = session.scalars(
        select(RegJob).where(RegJob.type == "train", RegJob.model_version == model.model_version).limit(1)
    ).first()
    if train_job is None and evaluation is not None and isinstance(evaluation.target, dict):
        export_job = session.get(RegJob, evaluation.target.get("export_job_id") or "")
        result = export_job.result if export_job is not None and isinstance(export_job.result, dict) else {}
        train_job_id = result.get("train_job_id")
        if isinstance(train_job_id, str):
            train_job = session.get(RegJob, train_job_id)
    if train_job is None or not isinstance(train_job.curve, list):
        return []
    return train_job.curve


@router.post("/models")
async def register_model() -> dict:
    """7.4.16 모델 버전 등록 (T-12)"""
    raise not_implemented("7.4.16")


@router.get("/models")
def list_models(
    session: Annotated[Session, Depends(get_session)],
    status: Optional[Literal["REGISTERED", "DELETED"]] = None,
) -> dict:
    """7.4.17 모델 버전 목록 (T-15)"""
    query = select(RegModel).order_by(RegModel.created_at.desc(), RegModel.model_version.desc())
    if status is not None:
        query = query.where(RegModel.status == status)
    models = session.scalars(query).all()
    evaluations = {
        e.evaluation_id: e
        for e in session.scalars(
            select(RegEvaluation).where(RegEvaluation.evaluation_id.in_([m.evaluation_id for m in models]))
        )
    } if models else {}
    serving = _serving_version(latest_deployment(session))

    items = []
    for model in models:
        evaluation = evaluations.get(model.evaluation_id)
        items.append({
            "model_version": model.model_version,
            "dataset_version": model.dataset_version,
            "test_set_version": _test_set_version(model, evaluation),
            **_metrics(model, evaluation),
            "threshold": model.threshold,
            "status": model.status,
            "serving": model.model_version == serving,
            "served_before": model.served_before,
            "deployable": model.deployable,
            "compared_with": model.compared_with,
            "memo": model.memo,
            "created_at": to_kst_iso(model.created_at),
        })
    return ok({"models": items})


@router.get("/models/{model_version}")
def get_model(model_version: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.18 모델 버전 상세 (T-15)"""
    model = _get_model(session, model_version)
    evaluation = session.get(RegEvaluation, model.evaluation_id)
    manifest = dict(model.manifest) if isinstance(model.manifest, dict) else {}
    manifest.setdefault("model_version", model.model_version)
    return ok({
        "manifest": manifest,
        "evaluation_id": model.evaluation_id,
        "roc_points": (evaluation.roc_points if evaluation is not None else None) or [],
        "train_curve": _train_curve(session, model, evaluation),
        "baselines": (evaluation.baselines if evaluation is not None else None) or [],
        "deployable": model.deployable,
        "compared_with": model.compared_with,
        "artifact_uri": model.artifact_uri,
        "status": model.status,
    })


@router.patch("/models/{model_version}")
def update_model_memo(
    model_version: str,
    body: UpdateMemoRequest,
    session: Annotated[Session, Depends(get_session)],
) -> dict:
    """7.4.19 버전 메모 수정 (T-16)"""
    model = _get_model(session, model_version)
    model.memo = body.memo
    session.commit()
    return ok({"model_version": model.model_version, "memo": model.memo})


def _package_dir(artifact_uri: str) -> Optional[Path]:
    """DATA_ROOT/models 아래의 폴더일 때만 경로를 돌려준다(그 밖은 지우지 않는다)."""
    models_root = (get_settings().data_root / MODELS_DIR).resolve()
    try:
        path = Path(artifact_uri).resolve()
        if not path.relative_to(models_root).parts:
            return None
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return path


@router.delete("/models/{model_version}")
def delete_model(model_version: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.20 버전 삭제 (T-16)"""
    model = _get_model(session, model_version)
    if model.status == "DELETED":
        return ok({"model_version": model.model_version, "status": "DELETED"}, "already deleted")

    deployment = latest_deployment(session)
    if deployment is not None and model.model_version in (deployment.serving_version, deployment.previous_version):
        raise TrainerError(Code.MODEL_STATE, f"serving or previous serving version cannot be deleted: {model_version}")

    model.status = "DELETED"
    session.commit()

    # 레지스트리를 먼저 DELETED로 바꾼 뒤 패키지를 지운다. 지우지 못하면 폴더만 남고(로그), 서빙 대상은 되지 않는다.
    removed = False
    package = _package_dir(model.artifact_uri)
    if package is None:
        logger.warning("model package outside DATA_ROOT/models, not removed: %s", model.model_version)
    elif package.is_dir():
        try:
            shutil.rmtree(package)
            removed = True
        except OSError as exc:
            logger.warning("model package removal failed: %s (%s)", model.model_version, type(exc).__name__)
    return ok({"model_version": model.model_version, "status": "DELETED", "package_removed": removed})
