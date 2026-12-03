"""7.4.21~7.4.23 서빙 설정 · 전환 · 롤백 (T-13, T-14).

- 7.4.21: 정식 서빙 설정 이력(reg_deployments)의 마지막 행을 그대로 돌려준다.
  정식 배포 전에는 /health와 같은 기준(app.serving.current_serving)으로 시험 서빙 또는 LLM_ONLY를 보이고,
  τ_LLM · LLM 모델 ID · 프롬프트 버전은 null이다
  (정해 준 값이 없으므로 서비스 설정값을 그대로 쓴다, design-changes 16번).
- 7.4.22 · 7.4.23은 등록된 모델(7.4.16, 시험셋 필요)이 있어야 해서 아직 뼈대(600)다.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.errors import not_implemented, ok
from app.core.timefmt import to_kst_iso
from app.db import get_session
from app.db.models import RegTrialServing
from app.serving import current_serving, latest_deployment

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


@router.put("/deployment")
async def switch_deployment() -> dict:
    """7.4.22 서빙 버전 전환 (T-13)"""
    raise not_implemented("7.4.22")


@router.post("/rollbacks")
async def rollback() -> dict:
    """7.4.23 롤백 (T-14)"""
    raise not_implemented("7.4.23")
