"""API 서버(8000) 쪽 서빙 연결: 무엇을 서빙할지 정하고(레지스트리), 판정 추론 프로세스(8001)를 부른다.

- current_serving: 정식 서빙 설정(reg_deployments)이 하나라도 있으면 최신 설정을 따른다.
  정식 배포 이력이 없을 때만 시험 서빙(design-changes 16번)을 사용하고, 둘 다 없으면 LLM_ONLY.
- InferenceClient: 8001 내부 경로를 짧은 제한 시간으로 부른다. 연결 실패 · 시간 초과 · 깨진 응답은 InferenceUnavailable.
  전송 함수를 바꿔 끼울 수 있다(시험).
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError
from app.db.models import RegDeployment, RegModel, RegTrialServing


@dataclass(frozen=True)
class ServingTarget:
    mode: str                      # CUSTOM / LLM_ONLY
    model_version: Optional[str]
    model_dir: Optional[str]
    threshold: Optional[float]


LLM_ONLY = ServingTarget("LLM_ONLY", None, None, None)


def latest_deployment(session: Session) -> Optional[RegDeployment]:
    """정식 서빙 설정 이력의 마지막 행(현재 설정). 정식 배포를 한 번도 안 했으면 None."""
    return session.scalars(
        select(RegDeployment).order_by(RegDeployment.deployment_seq.desc()).limit(1)
    ).first()


def current_serving(session: Session) -> ServingTarget:
    deployment = latest_deployment(session)
    if deployment is not None:
        if deployment.mode != "CUSTOM":
            return LLM_ONLY
        model = session.get(RegModel, deployment.serving_version)
        model_dir = model.artifact_uri if model is not None else None
        return ServingTarget("CUSTOM", deployment.serving_version, model_dir, deployment.threshold)

    trial = session.get(RegTrialServing, 1)
    if trial is None:
        return LLM_ONLY
    return ServingTarget("CUSTOM", trial.export_job_id, trial.model_dir, trial.threshold)


class InferenceUnavailable(Exception):
    """8001이 응답하지 않음(꺼짐 · 시간 초과 · 깨진 응답)."""


Transport = Callable[[str, str, Optional[bytes], dict, float], tuple]


def _urllib(method: str, url: str, body: Optional[bytes], headers: dict, timeout: float) -> tuple:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:   # 6xx 오류도 공통 응답 본문이 있다
        return exc.code, exc.read()


class InferenceClient:
    def __init__(self, base_url: str, api_key: str, transport: Optional[Transport] = None):
        self.base_url = base_url.rstrip("/")
        self._key = api_key
        self.transport = transport or _urllib

    def __repr__(self) -> str:
        return "<InferenceClient>"   # 키를 보이지 않는다

    def call(self, method: str, path: str, body: Optional[dict], timeout: float) -> dict:
        """공통 응답 본문({result_code, result_msg, data})을 돌려준다."""
        headers = {"X-API-Key": self._key, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            _, raw = self.transport(method, self.base_url + path, data, headers, max(timeout, 0.001))
            payload = json.loads(raw or b"{}")
        except (OSError, ValueError) as exc:   # URLError · timeout · 연결 끊김 · JSON 아님
            raise InferenceUnavailable(type(exc).__name__) from None
        if not isinstance(payload, dict) or "result_code" not in payload:
            raise InferenceUnavailable("malformed body")
        return payload

    def health(self, timeout: float = 0.3) -> dict:
        return self.call("GET", "/internal/health", None, timeout)

    def keepalive(self, target: ServingTarget, timeout: float = 1.0) -> dict:
        return self.call("POST", "/internal/keepalive", {
            "model_version": target.model_version, "model_dir": target.model_dir, "threshold": target.threshold,
        }, timeout)

    def score(self, body: dict, timeout: float) -> dict:
        return self.call("POST", "/internal/score", body, timeout)

    def check(self, target: ServingTarget, timeout: float = 180.0) -> dict:
        """배포 전 적재 점검. 8001이 없거나 실패하면 TrainerError(605 · 609)."""
        try:
            payload = self.call("POST", "/internal/check", {
                "model_version": target.model_version, "model_dir": target.model_dir, "threshold": target.threshold,
            }, timeout)
        except InferenceUnavailable as exc:
            raise TrainerError(Code.DEPLOY_FAILED, f"inference process unavailable: {exc}") from None
        code = payload.get("result_code")
        if code == 200:
            return payload.get("data") or {}
        if code == int(Code.GPU_BUSY):
            raise TrainerError(Code.GPU_BUSY, str(payload.get("result_msg") or "GPU busy"))
        raise TrainerError(Code.DEPLOY_FAILED, str(payload.get("result_msg") or "load check failed"))


_client: Optional[InferenceClient] = None


def get_inference_client() -> InferenceClient:
    global _client
    if _client is None:
        settings = get_settings()
        _client = InferenceClient(settings.inference_base_url, settings.trainer_api_key)
    return _client


def set_inference_client(client: Optional[InferenceClient]) -> None:
    """시험용: 가짜 전송을 쓰는 클라이언트로 바꾼다(None이면 다음 호출 때 새로 만든다)."""
    global _client
    _client = client
