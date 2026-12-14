"""7.4.21~7.4.23 서빙 설정 · 전환 · 롤백 (T-13, T-14).

- 7.4.21: 정식 서빙 설정 이력(reg_deployments)의 마지막 행을 그대로 돌려준다.
  정식 배포 전에는 /health와 같은 기준(app.serving.current_serving)으로 시험 서빙 또는 LLM_ONLY를 보이고,
  τ_LLM · LLM 모델 ID · 프롬프트 버전은 null이다
  (정해 준 값이 없으므로 서비스 설정값을 그대로 쓴다, design-changes 16번).
- 7.4.22 τ 변경(design-changes 22번): 정식 배포로 서빙 중인 등록 버전을 threshold(0 초과 1 미만)와 함께 보내면
  비교 · 점검 없이 τ만 바꾼 설정 한 행을 더한다(reason 필수). threshold를 빼면 그 버전 평가의 τ로 되돌린다.
  다른 버전에는 threshold를 줄 수 없다.
- 7.4.22: 서빙한 적 없는 등록 버전으로 전환. 서빙 중인 CUSTOM 버전이 있으면 같은 시험셋으로 비교(미달 614),
  없으면 등록 조건만 본다. 8001에서 나란히 올려 점검 질문 5건(실패 605, GPU 사용 중 609) 뒤 설정 한 행을 추가한다.
  실제 교체는 서비스 keepalive가 새 설정을 보고 한다. τ_LLM 등은 그 버전 평가의 SONNET_ONLY 결과.
- 7.4.23: previous · LLM_ONLY · 서빙했던 버전으로 되돌린다(서빙 이력 없음 · 삭제됨 610). LLM_ONLY는 점검 없이
  현재 τ_LLM · 모델 ID · 프롬프트 버전을 그대로 둔다.
"""

from typing import Annotated, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.errors import Code, TrainerError, ok
from app.core.timefmt import to_kst_iso
from app.core.trainlog import log_event
from app.db import get_session
from app.db.models import RegEvaluation, RegModel, RegTrialServing
from app.deploy_rules import (
    DEPLOY_LOCK,
    add_deployment,
    compare_models,
    deployment_view,
    load_check,
    serving_custom_version,
    usable_model,
)
from app.serving import current_serving, latest_deployment
from modules.evaluate.criteria import registration_failures

router = APIRouter(tags=["deployment"])


@router.get("/deployment")
def get_deployment(session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.21 현재 서빙 설정 (T-13)"""
    deployment = latest_deployment(session)
    if deployment is not None:
        return ok({
            "mode": deployment.mode,
            "serving_version": deployment.serving_version,
            "previous_version": deployment.previous_version,
            "threshold": deployment.threshold,
            "llm_only_threshold": deployment.llm_only_threshold,
            "llm_model_id": deployment.llm_model_id,
            "llm_prompt_version": deployment.llm_prompt_version,
            "deployed_at": to_kst_iso(deployment.deployed_at),
        })

    target = current_serving(session)
    trial = session.get(RegTrialServing, 1) if target.mode == "CUSTOM" else None
    return ok({
        "mode": target.mode,
        "serving_version": target.model_version,
        "previous_version": None,
        "threshold": target.threshold,
        "llm_only_threshold": None,
        "llm_model_id": None,
        "llm_prompt_version": None,
        "deployed_at": to_kst_iso(trial.enabled_at) if trial is not None else None,
    }, "trial serving" if trial is not None else "")


class SwitchRequest(BaseModel):
    model_version: str = Field(min_length=1, max_length=20)
    threshold: Optional[float] = Field(default=None, gt=0, lt=1)  # 서빙 중인 버전의 τ만 바꿀 때
    reason: Optional[str] = Field(default=None, max_length=500)


class RollbackRequest(BaseModel):
    target: str = Field(min_length=1, max_length=20)  # previous · LLM_ONLY · 서빙했던 버전(judge-vN)
    reason: Optional[str] = Field(default=None, max_length=500)


def _log(event: str, row, reason: Optional[str], extra: dict) -> None:
    log_event(event, f"serving {row.mode} {row.serving_version or ''}".strip(),
              meta={"mode": row.mode, "serving_version": row.serving_version,
                    "previous_version": row.previous_version, "threshold": row.threshold,
                    "llm_only_threshold": row.llm_only_threshold, "reason": reason, **extra})


@router.put("/deployment")
def switch_deployment(body: SwitchRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.22 서빙 버전 전환 (T-13)"""
    with DEPLOY_LOCK:
        session.expire_all()  # 잠금을 기다리는 사이 다른 요청이 바꾼 이력을 다시 읽는다
        return _switch(body, session)


def _switch(body: SwitchRequest, session: Session) -> dict:
    model = usable_model(session, body.model_version)
    serving = serving_custom_version(session)
    if serving == model.model_version:
        return _change_threshold(body, session, model)
    if body.threshold is not None:
        raise TrainerError(Code.MODEL_STATE, f"threshold can only be changed for the serving version ({serving})")
    if model.served_before:
        raise TrainerError(Code.MODEL_STATE, f"{model.model_version} was served before: use rollback")
    if serving is not None:  # 요청 시점의 서빙 버전과 같은 시험셋으로 비교(7.4.14)
        result = compare_models(session, session.get(RegModel, serving), model)
        if not result["deployable"]:
            raise TrainerError(Code.DEPLOY_CRITERIA, f"not deployable over {serving}: {result['reason']}", result)
    else:  # 첫 배포 · LLM_ONLY: 등록 조건만 본다
        evaluation = session.get(RegEvaluation, model.evaluation_id)
        failures = registration_failures(evaluation.test_set_version if evaluation else None,
                                         (evaluation.metrics if evaluation else None) or {},
                                         evaluation.baselines if evaluation else None)
        if failures:
            raise TrainerError(Code.DEPLOY_CRITERIA, "registration conditions not met: " + "; ".join(failures))
    check = load_check(model)
    row = add_deployment(session, "SWITCH", body.reason, model)
    _log("deployment.switched", row, body.reason, {"load_check": check})
    return ok(deployment_view(row))


def _change_threshold(body: SwitchRequest, session: Session, model: RegModel) -> dict:
    """같은 버전 · 같은 가중치라 비교 · 적재 점검 없이 τ만 바꾼다. 서비스 keepalive가 새 τ를 8001에 전달한다."""
    if not (body.reason or "").strip():
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "reason is required to change the threshold")
    row = add_deployment(session, "SWITCH", body.reason, model, threshold=body.threshold)
    _log("deployment.threshold_changed", row, body.reason, {"evaluated_threshold": model.threshold})
    return ok(deployment_view(row))


@router.post("/rollbacks")
def rollback(body: RollbackRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.23 롤백 (T-14). 이미 서빙해 검증된 버전이라 배포 비교 없이 적재 점검만 한다."""
    with DEPLOY_LOCK:
        session.expire_all()
        return _rollback(body, session)


def _rollback(body: RollbackRequest, session: Session) -> dict:
    current = latest_deployment(session)
    if body.target == "LLM_ONLY":
        row = add_deployment(session, "ROLLBACK", body.reason, None)
        _log("deployment.rolled_back", row, body.reason, {})
        return ok(deployment_view(row))
    version = body.target
    if body.target == "previous":
        version = current.previous_version if current is not None else None
        if version is None:
            raise TrainerError(Code.MODEL_STATE, "no previous serving version")
    model = usable_model(session, version)
    if not model.served_before:
        raise TrainerError(Code.MODEL_STATE, f"{version} has never been served: use PUT /deployment")
    if current is not None and current.mode == "CUSTOM" and current.serving_version == version:
        raise TrainerError(Code.MODEL_STATE, f"{version} is already serving")
    check = load_check(model)
    row = add_deployment(session, "ROLLBACK", body.reason, model)
    _log("deployment.rolled_back", row, body.reason, {"load_check": check})
    return ok(deployment_view(row))
