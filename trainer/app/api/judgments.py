"""7.4.26 판정 추론 (T-18)과 판정 모델 적재 유지(keepalive, 백엔드 v1.4 R1 · design-changes 3번).

- POST /judge-model/keepalive: worker가 강연 중 1분마다 부른다. 서빙 버전을 추론 프로세스(8001)에 전달해
  없으면 올리고 임대를 5분 연장한다. 응답 {loaded, loading, expires_at}(값이 없으면 null).
  서빙 모드가 LLM_ONLY거나 서빙 설정이 없으면 올리지 않고 200 {loaded: false}.
  학습 · 평가 · 변환이 GPU를 쓰는 중이고 모델이 안 올라가 있으면 609. 8001이 응답하지 않으면 600.
  백그라운드 적재가 실패했으면 605로 기록한다(같은 버전 · 같은 사유는 한 번, 기존 모델은 유지된다).
- POST /judgments: 후보(최대 20개)를 한 배치로 채점해 판정한다. 판정할 수 없으면(LLM_ONLY · 미적재 · 교체 직후 ·
  채점 대기 · 8001 응답 없음 · 시간 초과) 바로 611(HTTP 503) → 서비스는 그 질문만 LLM_ONLY.
  worker 제한 시간(800 ms) 안에 끝나도록 요청이 들어온 시각부터 예산을 잰다.
  질문 · 근거 내용은 로그 · 오류 메시지에 남기지 않는다.
"""

import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, ok
from app.db import get_session
from app.jobs.runner import get_runner
from app.serving import InferenceUnavailable, current_serving, get_inference_client

router = APIRouter(tags=["judgments"])

MAX_CANDIDATES = 20
RESPONSE_MARGIN_S = 0.1     # 8000의 응답 직렬화 · 터널 여유
MAX_QUEUE_WAIT_S = 0.3      # 다른 질문을 채점 중이면 이만큼까지만 기다린다
_recorded_load_errors: set = set()


# ---- keepalive ------------------------------------------------------------------------


def _record_load_error(session: Session, error: object) -> None:
    # 실패가 이어지면 keepalive(1분)마다 다시 시도하므로, 같은 버전 · 같은 사유는 한 번만 남긴다
    key = (error.get("target_version"), error.get("message")) if isinstance(error, dict) else None
    if key is None or key in _recorded_load_errors:
        return
    _recorded_load_errors.add(key)
    from modules.fault import record_fault

    record_fault(int(Code.DEPLOY_FAILED), "inference", None,
                 f"judge model load failed ({error.get('target_version')}): {error.get('message')}", session=session)


@router.post("/judge-model/keepalive")
def keepalive(session: Annotated[Session, Depends(get_session)]) -> dict:
    """판정 모델 적재 유지 (design-changes 3번, 백엔드 v1.4 R1)"""
    target = current_serving(session)
    if target.mode != "CUSTOM" or not target.model_dir:
        return ok({"loaded": False, "loading": False, "expires_at": None}, "serving mode is LLM_ONLY")
    client = get_inference_client()
    try:
        busy = get_runner().gpu_job(session)
        if busy is not None:
            current = client.health().get("data") or {}
            if current.get("model_version") != target.model_version or not current.get("loaded"):
                raise TrainerError(Code.GPU_BUSY, f"GPU in use by {busy}")
        payload = client.keepalive(target)
    except InferenceUnavailable:
        raise TrainerError(Code.INTERNAL, "inference process not responding") from None
    code = payload.get("result_code")
    if code == int(Code.GPU_BUSY):
        raise TrainerError(Code.GPU_BUSY, str(payload.get("result_msg") or "GPU in use"))
    if code != 200:
        raise TrainerError(Code.INTERNAL, f"inference process answered {code}")
    data = payload.get("data") or {}
    _record_load_error(session, data.get("last_error"))
    return ok({
        "loaded": bool(data.get("loaded")) and data.get("model_version") == target.model_version,
        "loading": bool(data.get("loading")),
        "expires_at": data.get("expires_at"),
    })


# ---- 7.4.26 ---------------------------------------------------------------------------


class Candidate(BaseModel):
    evidence_id: str = Field(min_length=1, max_length=64)
    evidence_type: Literal["DOCUMENT", "TRANSCRIPT"]
    text: str


class JudgmentRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1)
    candidates: list[Candidate] = Field(min_length=1, max_length=MAX_CANDIDATES)
    top_k: int = Field(default=5, ge=1, le=MAX_CANDIDATES)


@router.post("/judgments")
def create_judgment(body: JudgmentRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.26 판정 추론 (T-18)"""
    started = time.perf_counter()
    ids = [c.evidence_id for c in body.candidates]
    if len(set(ids)) != len(ids):
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "duplicate evidence_id in candidates")
    target = current_serving(session)
    if target.mode != "CUSTOM":
        raise TrainerError(Code.INFERENCE_FAILED, "serving mode is LLM_ONLY")

    budget = get_settings().judge_timeout_ms / 1000 - RESPONSE_MARGIN_S - (time.perf_counter() - started)
    if budget <= 0:
        raise TrainerError(Code.INFERENCE_FAILED, "judgment deadline passed")
    wait = min(MAX_QUEUE_WAIT_S, budget / 2)
    request = {
        "question": body.question,
        "candidates": [{"evidence_id": c.evidence_id, "text": c.text} for c in body.candidates],
        "top_k": body.top_k,
        "wait_ms": int(wait * 1000),
    }
    try:
        payload = get_inference_client().score(request, timeout=budget)
    except InferenceUnavailable:
        raise TrainerError(Code.INFERENCE_FAILED, "inference process not responding") from None
    if payload.get("result_code") != 200 or not isinstance(payload.get("data"), dict):
        raise TrainerError(Code.INFERENCE_FAILED, str(payload.get("result_msg") or "judge model unavailable"))
    data = payload["data"]
    data["latency_ms"] = int((time.perf_counter() - started) * 1000)
    return ok(data)
