"""시험셋 전 fp16 변환본 시험 서빙 제어(design-changes 16번).

학과 서버의 AI 담당자가 팀 연동 · 시연 확인에만 쓴다. backend TrainerClient가 호출하는 7.4 서비스 API가 아니다.
정식 배포 이력이 하나라도 있으면 app.serving.current_serving은 언제나 정식 배포를 우선한다.
"""

from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, ok
from app.core.timefmt import to_kst_iso
from app.db import get_session
from app.db.models import RegDeployment, RegEvaluation, RegJob, RegTrialServing, utcnow

router = APIRouter(tags=["trial-serving"])


class TrialServingRequest(BaseModel):
    evaluation_id: str = Field(min_length=1, max_length=20)


def _has_deployment(session: Session) -> bool:
    return session.scalars(select(RegDeployment.deployment_seq).limit(1)).first() is not None


def _data(session: Session, trial: Optional[RegTrialServing]) -> dict:
    return {
        "enabled": trial is not None,
        "export_job_id": trial.export_job_id if trial is not None else None,
        "evaluation_id": trial.evaluation_id if trial is not None else None,
        "threshold": trial.threshold if trial is not None else None,
        "model_dir": trial.model_dir if trial is not None else None,
        "enabled_at": to_kst_iso(trial.enabled_at) if trial is not None else None,
        "overridden_by_deployment": _has_deployment(session),
    }


def _export_model_dir(session: Session, evaluation: RegEvaluation) -> tuple:
    target = evaluation.target if isinstance(evaluation.target, dict) else {}
    export_job_id = target.get("export_job_id")
    if not isinstance(export_job_id, str) or not export_job_id:
        raise TrainerError(Code.NOT_FOUND, f"evaluation has no export target: {evaluation.evaluation_id}")

    export_job = session.get(RegJob, export_job_id)
    if export_job is None or export_job.type != "export":
        raise TrainerError(Code.NOT_FOUND, f"export job not found: {export_job_id}")
    if export_job.status != "SUCCEEDED":
        raise TrainerError(Code.MODEL_STATE, f"export job is not SUCCEEDED: {export_job_id}")
    result = export_job.result if isinstance(export_job.result, dict) else {}
    model_uri = result.get("model_uri")
    if not model_uri:
        raise TrainerError(Code.MODEL_STATE, f"export job has no model_uri: {export_job_id}")

    exports_root = (get_settings().data_root / "exports").resolve()
    try:
        model_dir = Path(model_uri).resolve()
        relative = model_dir.relative_to(exports_root)
        if not relative.parts:
            raise ValueError("exports root is not an export model directory")
    except (OSError, RuntimeError, TypeError, ValueError):
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "export model_uri must be inside DATA_ROOT/exports") from None
    return export_job_id, model_dir


@router.get("/trial-serving")
def get_trial_serving(session: Annotated[Session, Depends(get_session)]) -> dict:
    return ok(_data(session, session.get(RegTrialServing, 1)))


@router.put("/trial-serving")
def enable_trial_serving(
    body: TrialServingRequest,
    session: Annotated[Session, Depends(get_session)],
) -> dict:
    evaluation = session.get(RegEvaluation, body.evaluation_id)
    if evaluation is None:
        raise TrainerError(Code.NOT_FOUND, f"evaluation not found: {body.evaluation_id}")

    evaluation_job = session.get(RegJob, body.evaluation_id)
    if evaluation_job is None or evaluation_job.status != "SUCCEEDED":
        status = evaluation_job.status if evaluation_job is not None else "missing"
        raise TrainerError(Code.MODEL_STATE, f"evaluation job is not SUCCEEDED: {body.evaluation_id} ({status})")

    export_job_id, model_dir = _export_model_dir(session, evaluation)
    metrics = evaluation.metrics if isinstance(evaluation.metrics, dict) else {}
    threshold = evaluation.threshold
    threshold_valid = (
        not isinstance(threshold, bool)
        and isinstance(threshold, (int, float))
        and 0 <= threshold <= 1
    )
    if metrics.get("precision_ok") is not True or not threshold_valid:
        raise TrainerError(
            Code.MODEL_STATE,
            "trial serving needs precision_ok=true and an evaluation threshold between 0 and 1",
        )

    trial = session.get(RegTrialServing, 1)
    if trial is None:
        trial = RegTrialServing(id=1)
        session.add(trial)
    trial.export_job_id = export_job_id
    trial.evaluation_id = evaluation.evaluation_id
    trial.model_dir = str(model_dir)
    trial.threshold = float(threshold)
    trial.enabled_at = utcnow()
    session.commit()
    session.refresh(trial)
    return ok(
        _data(session, trial),
        "team testing and demo only; an official deployment always takes precedence",
    )


@router.delete("/trial-serving")
def disable_trial_serving(session: Annotated[Session, Depends(get_session)]) -> dict:
    trial = session.get(RegTrialServing, 1)
    if trial is not None:
        session.delete(trial)
        session.commit()
    return ok(_data(session, None), "trial serving disabled")
