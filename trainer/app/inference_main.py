"""판정 추론 프로세스 진입점 (2.3, 6.4.11, 6.4.14). 학습 · 평가 · 변환과 분리해 따로 띄운다.

임대 방식(design-changes 3번): API 서버(8000)가 keepalive를 전달할 때 fp16 모델을 GPU에 올리고, 마지막 keepalive
5분 뒤 내린다. 127.0.0.1:8001 내부 전용이며 외부 · 터널에는 열지 않는다. 학과 서버를 다른 사용자와 같이 쓰므로
내부 경로도 같은 X-API-Key를 요구한다. DB에는 쓰지 않는다(무엇을 올릴지는 8000이 정해 보낸다).

실행: uv run uvicorn app.inference_main:app --app-dir trainer --host 127.0.0.1 --port 8001
채점기는 INFERENCE_SCORER("모듈:이름", 기본 torch)로 바꿀 수 있다(시험용).
"""

import importlib
import os
import threading
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from app.core.errors import Code, TrainerError, ok, register_error_handlers
from app.core.security import require_api_key
from modules.inference import MAX_CANDIDATES, GpuBusy, JudgeEngine, NotReady, Target

DEFAULT_SCORER = "modules.inference.torch_scorer:TorchScorerFactory"
EXPIRE_CHECK_SECONDS = 5.0

_engine: Optional[JudgeEngine] = None


def _load(path: str):
    module_name, _, attr = path.partition(":")
    return getattr(importlib.import_module(module_name), attr)


def build_engine() -> JudgeEngine:
    from app.core.config import get_settings
    from app.core.gpu_lock import GpuLock, gpu_lock_path

    factory = _load(os.environ.get("INFERENCE_SCORER", DEFAULT_SCORER))()
    return JudgeEngine(factory, GpuLock(gpu_lock_path(get_settings().data_root)))


def get_engine() -> JudgeEngine:
    if _engine is None:
        raise TrainerError(Code.INFERENCE_FAILED, "inference engine not started")
    return _engine


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _engine
    if _engine is None:
        _engine = build_engine()
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(EXPIRE_CHECK_SECONDS):
            _engine.expire()

    watcher = threading.Thread(target=watch, daemon=True, name="lease-watch")
    watcher.start()
    try:
        yield
    finally:
        stop.set()
        _engine.shutdown()


app = FastAPI(title="EasyQ 판정 추론", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=lifespan, dependencies=[Depends(require_api_key)])
register_error_handlers(app)


class KeepaliveBody(BaseModel):
    model_version: str = Field(min_length=1, max_length=40)
    model_dir: str = Field(min_length=1)
    threshold: float = Field(ge=0, le=1)


class Candidate(BaseModel):
    evidence_id: str = Field(min_length=1)
    text: str


class ScoreBody(BaseModel):
    question: str
    candidates: list[Candidate] = Field(min_length=1, max_length=MAX_CANDIDATES)
    top_k: int = Field(default=5, ge=1, le=MAX_CANDIDATES)
    wait_ms: int = Field(default=0, ge=0, le=800)


@app.get("/internal/health")
def internal_health() -> dict:
    return ok(get_engine().status())


@app.post("/internal/keepalive")
def internal_keepalive(body: KeepaliveBody) -> dict:
    try:
        return ok(get_engine().load_model(Target(body.model_version, body.model_dir, body.threshold)))
    except GpuBusy as busy:
        raise TrainerError(Code.GPU_BUSY, f"GPU in use by {busy}") from None


@app.post("/internal/check")
def internal_check(body: KeepaliveBody) -> dict:
    """배포 전 적재 점검(7.4.22 · 7.4.23). 서빙 중인 모델은 바꾸지 않는다."""
    try:
        return ok(get_engine().check_model(Target(body.model_version, body.model_dir, body.threshold)))
    except GpuBusy as busy:
        raise TrainerError(Code.GPU_BUSY, f"GPU in use by {busy}") from None
    except ValueError as failed:
        raise TrainerError(Code.DEPLOY_FAILED, f"load check failed: {failed}") from None


@app.post("/internal/score")
def internal_score(body: ScoreBody) -> dict:
    candidates = [{"evidence_id": c.evidence_id, "text": c.text} for c in body.candidates]
    try:
        return ok(get_engine().judge(body.question, candidates, body.top_k, body.wait_ms / 1000))
    except NotReady as reason:
        raise TrainerError(Code.INFERENCE_FAILED, str(reason)) from None
