"""등록 · 비교 · 전환 · 롤백이 같이 쓰는 레지스트리 판단(7.4.14 · 7.4.16 · 7.4.22 · 7.4.23).

- 모델 버전의 평가: 등록에 쓴 평가가 그 시험셋이면 그것, 아니면 그 버전을 대상으로 한 같은 시험셋의 성공한 평가.
  기준 버전에 그 시험셋 평가가 없으면 비교하지 않고 "먼저 평가" 사유를 돌려준다
  (설계서는 자동으로 먼저 평가하지만, 등록된 버전 평가(7.4.12 model_version)가 아직 없다 → design-changes 19번).
- 서빙 설정 한 행 추가(reg_deployments). 학습 쪽 정보의 원본이라 API 프로세스만 쓴다.
"""

import threading
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Code, TrainerError
from app.db.models import RegDeployment, RegEvaluation, RegJob, RegModel
from app.serving import ServingTarget, get_inference_client, latest_deployment
from modules.evaluate.criteria import compare, registration_failures, value

# 전환 · 롤백은 비교 → 적재 점검 → 설정 추가를 한 번에 하나씩(중복 클릭으로 이력이 꼬이지 않게)
DEPLOY_LOCK = threading.Lock()


def model_evaluation(session: Session, model: RegModel, test_set_version: str) -> Optional[RegEvaluation]:
    own = session.get(RegEvaluation, model.evaluation_id)
    if own is not None and own.test_set_version == test_set_version:
        return own
    rows = session.scalars(
        select(RegEvaluation)
        .join(RegJob, RegJob.job_id == RegEvaluation.evaluation_id)
        .where(RegJob.status == "SUCCEEDED", RegEvaluation.test_set_version == test_set_version)
        .order_by(RegEvaluation.created_at.desc())
    ).all()
    for evaluation in rows:
        if isinstance(evaluation.target, dict) and evaluation.target.get("model_version") == model.model_version:
            return evaluation
    return None


def summary(model: RegModel, evaluation: Optional[RegEvaluation]) -> dict:
    metrics = (evaluation.metrics if evaluation is not None else None) or {}
    return {"version": model.model_version,
            "evaluation_id": evaluation.evaluation_id if evaluation is not None else None,
            "roc_auc": value(metrics.get("roc_auc")),
            "false_answer_rate": value(metrics.get("false_answer_rate")),
            "tpr": value(metrics.get("tpr"))}


def compare_models(session: Session, base: RegModel, candidate: RegModel,
                   test_set_version: Optional[str] = None) -> dict:
    """7.4.14. 기준 · 새 버전을 같은 시험셋으로 비교한다. 평가가 없으면 deployable = false와 사유."""
    own = session.get(RegEvaluation, candidate.evaluation_id)
    test_set_version = test_set_version or (own.test_set_version if own is not None else None)
    cand_ev = model_evaluation(session, candidate, test_set_version) if test_set_version else None
    base_ev = model_evaluation(session, base, test_set_version) if test_set_version else None
    result = {"base": summary(base, base_ev), "candidate": summary(candidate, cand_ev),
              "test_set_version": test_set_version}
    missing = [m.model_version for m, e in ((candidate, cand_ev), (base, base_ev)) if e is None]
    if missing:
        return {**result, "deployable": False,
                "reason": f"no evaluation on {test_set_version} for {', '.join(missing)}: evaluate first"}
    failures = registration_failures(test_set_version, cand_ev.metrics or {}, cand_ev.baselines)
    deployable, reasons = compare(failures, cand_ev.metrics or {}, base_ev.metrics or {})
    return {**result, "deployable": deployable, "reason": "; ".join(reasons) or None}


def serving_custom_version(session: Session) -> Optional[str]:
    """정식 서빙 설정의 CUSTOM 버전(시험 서빙 · LLM_ONLY면 None)."""
    deployment = latest_deployment(session)
    if deployment is None or deployment.mode != "CUSTOM":
        return None
    return deployment.serving_version


def usable_model(session: Session, model_version: str) -> RegModel:
    model = session.get(RegModel, model_version)
    if model is None:
        raise TrainerError(Code.NOT_FOUND, f"model not found: {model_version}")
    if model.status != "REGISTERED":
        raise TrainerError(Code.MODEL_STATE, f"model is {model.status}: {model_version}")
    return model


def load_check(model: RegModel) -> dict:
    """8001에서 새 모델을 나란히 올려 점검 질문 5건(6.4.11). 실패 605, GPU 사용 중 609."""
    return get_inference_client().check(ServingTarget("CUSTOM", model.model_version, model.artifact_uri,
                                                      model.threshold))


def add_deployment(session: Session, operation: str, reason: Optional[str], model: Optional[RegModel],
                   threshold: Optional[float] = None) -> RegDeployment:
    """서빙 설정 한 행. model이 없으면 LLM_ONLY(현재 τ_LLM · 모델 ID · 프롬프트 버전 유지).

    CUSTOM이면 그 버전의 τ(threshold를 주면 그 값, design-changes 22번)와 그 버전 평가의 SONNET_ONLY 결과
    (τ_LLM · 모델 ID · 프롬프트 버전)를 쓴다. 평가에 SONNET_ONLY가 없으면 현재 값을 그대로 둔다.
    previous_version은 마지막으로 서빙한 CUSTOM 버전이다(같은 버전의 τ만 바꾸면 이전 값을 그대로 둔다).
    """
    current = latest_deployment(session)
    llm = {"llm_only_threshold": current.llm_only_threshold if current is not None else None,
           "llm_model_id": current.llm_model_id if current is not None else None,
           "llm_prompt_version": current.llm_prompt_version if current is not None else None}
    previous = None
    if current is not None:
        same = model is not None and current.mode == "CUSTOM" and current.serving_version == model.model_version
        previous = current.serving_version if current.mode == "CUSTOM" and not same else current.previous_version
    if model is not None:
        evaluation = session.get(RegEvaluation, model.evaluation_id)
        llm_only = evaluation.llm_only if evaluation is not None and isinstance(evaluation.llm_only, dict) else None
        if llm_only and llm_only.get("threshold") is not None:
            llm = {"llm_only_threshold": float(llm_only["threshold"]), "llm_model_id": llm_only.get("llm_model_id"),
                   "llm_prompt_version": llm_only.get("llm_prompt_version")}
        if previous == model.model_version:  # LLM_ONLY에서 직전 버전으로 돌아가는 경우
            previous = None
        row = RegDeployment(mode="CUSTOM", serving_version=model.model_version, previous_version=previous,
                            threshold=threshold if threshold is not None else model.threshold,
                            operation=operation, reason=reason, **llm)
        model.served_before = True
    else:
        row = RegDeployment(mode="LLM_ONLY", serving_version=None, previous_version=previous, threshold=None,
                            operation=operation, reason=reason, **llm)
    session.add(row)
    session.commit()
    return row


def deployment_view(row: RegDeployment) -> dict:
    return {"mode": row.mode, "serving_version": row.serving_version, "previous_version": row.previous_version,
            "threshold": row.threshold, "llm_only_threshold": row.llm_only_threshold,
            "llm_model_id": row.llm_model_id, "llm_prompt_version": row.llm_prompt_version}
