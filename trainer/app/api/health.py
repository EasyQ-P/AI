"""7.4.1 서버 상태 확인 (T-19). worker 판정 어댑터가 10초마다 부른다."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.errors import ok
from app.db import get_session
from app.jobs.runner import get_runner
from app.serving import InferenceUnavailable, current_serving, get_inference_client

router = APIRouter(tags=["health"])


@router.get("/health")
def health(session: Annotated[Session, Depends(get_session)]) -> dict:
    target = current_serving(session)
    loaded = False
    if target.mode == "CUSTOM":
        # 적재 여부는 추론 프로세스(8001)에 짧게 묻는다. 서빙 버전과 같은 모델이 올라가 있어야 true.
        try:
            data = get_inference_client().health().get("data") or {}
            loaded = bool(data.get("loaded")) and data.get("model_version") == target.model_version
        except InferenceUnavailable:
            loaded = False
    return ok({
        # 임대 방식(design-changes 3번)에서는 강연이 없을 때 미적재가 정상이라 status에 반영하지 않는다.
        "status": "ok",
        "mode": target.mode,
        "serving_version": target.model_version,
        "threshold": target.threshold,
        "gpu_busy": get_runner().gpu_job(session) is not None,
        "model_loaded": loaded,  # 백엔드 v1.4 R2
    })
