"""추론 인터페이스 모듈 — T-13(적재), T-18(판정), T-19(상태). 판정 추론 프로세스(127.0.0.1:8001)가 쓴다.

임대(lease) 방식(design-changes 3번): API 서버가 keepalive를 전달하면 모델이 없을 때 백그라운드로 올리고,
마지막 keepalive 뒤 LEASE_SECONDS가 지나면 내린다. 모델이 올라가 있는 동안 GPU 공용 잠금을 잡는다
(학습 · 평가 · 변환과 GPU 0번을 같이 쓰지 않기 위해).
다른 버전으로 바꿀 때는 기존 모델로 계속 판정하면서 새 모델을 나란히 올리고,
시험 질문 5건으로 점검한 뒤에만 바꾼다(6.4.11).

점수는 로짓의 시그모이드 확률이다(평가에서 τ를 정한 단위와 같다).
채점은 한 번에 한 배치만 하고, 밀려 있으면 기다리지 않고 NotReady(→ 611)로 돌려보낸다(800 ms 예산).
"""

import math
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Protocol

from modules.evaluate import sigmoid

LEASE_SECONDS = 300.0
MAX_CANDIDATES = 20
# 적재 점검용 질문 5건(6.4.11). 점수가 개수만큼 유한한 실수로 나오는지만 본다.
CHECK_ITEMS = [
    ("What is backpropagation?", "Backpropagation computes gradients layer by layer using the chain rule."),
    ("역전파에서 기울기 소실은 왜 생기나요?", "층이 깊어지면 작은 미분값이 계속 곱해져 기울기가 0에 가까워진다."),
    ("What does the slide say about caching?", "A cache keeps recently used data close to the processor."),
    ("오늘 강의 주제가 뭔가요?", "이번 시간에는 운영체제의 프로세스 스케줄링을 다룬다."),
    ("Is this a good idea?", "The lecture covers sorting algorithms and their complexity."),
]


class Scorer(Protocol):
    def score(self, items: list) -> list: ...
    def close(self) -> None: ...


class ScorerFactory(Protocol):
    def open(self, model_dir: Path, precision: str) -> Scorer: ...


class GpuLockLike(Protocol):
    def try_acquire(self, owner: str) -> bool: ...
    def release(self) -> None: ...
    def holder(self) -> Optional[str]: ...


class NotReady(Exception):
    """판정할 수 없음(미적재 · 교체 · 만료 · 채점 대기) → API는 611."""


class GpuBusy(Exception):
    """GPU 공용 잠금을 다른 쪽(학습 · 평가 · 변환 작업)이 잡고 있음 → API는 609."""


@dataclass(frozen=True)
class Target:
    model_version: str
    model_dir: str
    threshold: float


@dataclass
class _Loaded:
    target: Target
    scorer: Scorer


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


class JudgeEngine:
    def __init__(self, factory: ScorerFactory, gpu_lock: GpuLockLike, lease_seconds: float = LEASE_SECONDS,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self.factory = factory
        self.gpu_lock = gpu_lock
        self.lease_seconds = lease_seconds
        self.clock = clock
        self.wall = wall
        self._state = threading.Lock()      # 아래 상태 필드
        self._scoring = threading.Lock()    # 한 번에 한 배치 · 모델 닫기와 채점이 겹치지 않게
        self._loaded: Optional[_Loaded] = None
        self._loading: Optional[Target] = None
        self._generation = 0                # 적재 시작 · 내림마다 올림. 늦게 끝난 이전 적재가 최신 상태를 덮지 않게
        self._lease_until = 0.0
        self._last_error: Optional[dict] = None
        self._loaders = 0                   # 실행 중인 적재 스레드 수. 0이 되고 모델도 없을 때만 GPU 잠금을 놓는다
        self._checking = False              # 배포 전 점검 중(check_model). 그동안 새 keepalive 적재는 시작하지 않는다

    # ---- 적재 (T-13) ------------------------------------------------------------------

    def load_model(self, target: Target) -> dict:
        """keepalive: 임대를 연장하고, 목표 버전이 없으면 백그라운드로 올린다. 멱등. 다른 쪽이 GPU를 쓰면 GpuBusy."""
        with self._state:
            if not self._holds_gpu() and not self.gpu_lock.try_acquire(f"inference:{target.model_version}"):
                raise GpuBusy(self.gpu_lock.holder() or "unknown")
            self._lease_until = self.clock() + self.lease_seconds
            loaded = self._loaded
            if loaded is not None and loaded.target.model_version == target.model_version \
                    and loaded.target.model_dir == target.model_dir:
                if loaded.target.threshold != target.threshold:
                    self._loaded = _Loaded(target, loaded.scorer)   # τ만 바뀜(같은 패키지)
                if self._loading is not None:
                    self._generation += 1       # 진행 중이던 다른 버전 교체를 취소(그 적재는 끝나면 버린다)
                    self._loading = None
            elif self._checking:
                pass  # 배포 전 점검이 끝난 뒤 다음 keepalive에서 올린다(모델을 셋 이상 올리지 않는다)
            elif self._loading != target:
                self._generation += 1
                self._loading = target
                self._loaders += 1
                threading.Thread(target=self._load, args=(target, self._generation), daemon=True,
                                 name=f"load-{target.model_version}").start()
            return self._status_locked()

    def check_model(self, target: Target) -> dict:
        """배포 전 점검(7.4.22 · 7.4.23): 새 모델을 기존 모델과 나란히 올려 점검 질문 5건을 채점하고 내린다.

        서빙 중인 모델은 그대로 둔다(교체는 서비스 keepalive가 새 서빙 설정으로 한다). 다른 쪽이 GPU를 쓰면 GpuBusy,
        적재 · 채점이 실패하면 ValueError(사유). 동기로 돈다.
        """
        with self._state:
            # 한 번에 모델 하나만 더 올린다: 다른 점검이나 keepalive 적재가 진행 중이면 609
            if self._checking or self._loading is not None:
                raise GpuBusy(f"inference:{'check' if self._checking else 'loading'}")
            if not self._holds_gpu() and not self.gpu_lock.try_acquire(f"inference-check:{target.model_version}"):
                raise GpuBusy(self.gpu_lock.holder() or "unknown")
            self._loaders += 1
            self._checking = True
        scorer: Optional[Scorer] = None
        try:
            started = self.clock()
            scorer = self.factory.open(Path(target.model_dir), "fp16")
            scores = scorer.score(CHECK_ITEMS)
            if len(scores) != len(CHECK_ITEMS) or not all(isinstance(s, float) and math.isfinite(s) for s in scores):
                raise ValueError("check questions did not return finite scores")
            return {"model_version": target.model_version, "checked_items": len(scores),
                    "load_check_ms": int((self.clock() - started) * 1000)}
        except Exception as exc:  # noqa: BLE001 — 어떤 실패든 서빙 중인 모델은 그대로 두고 사유만 돌려준다
            raise ValueError(f"{type(exc).__name__}: {str(exc)[:200]}") from None
        finally:
            if scorer is not None:
                scorer.close()
            with self._state:
                self._loaders -= 1
                self._checking = False
                self._release_gpu_if_idle()

    def _holds_gpu(self) -> bool:
        return self._loaded is not None or self._loaders > 0

    def _release_gpu_if_idle(self) -> None:
        """_state를 잡은 채로 부른다. 올라간 모델도 실행 중인 적재도 없으면 GPU 잠금을 놓는다."""
        if not self._holds_gpu():
            self.gpu_lock.release()

    def _load(self, target: Target, generation: int) -> None:
        scorer: Optional[Scorer] = None
        error: Optional[Exception] = None
        try:
            scorer = self.factory.open(Path(target.model_dir), "fp16")
            scores = scorer.score(CHECK_ITEMS)
            if len(scores) != len(CHECK_ITEMS) or not all(isinstance(s, float) and math.isfinite(s) for s in scores):
                raise ValueError("check questions did not return finite scores")
        except Exception as exc:  # noqa: BLE001 — 어떤 실패든 기존 모델을 유지하고 사유를 남긴다
            error = exc
            if scorer is not None:
                scorer.close()
                scorer = None

        with self._scoring, self._state:
            current = generation == self._generation and self.clock() < self._lease_until
            if error is not None:
                if generation == self._generation:
                    self._loading = None
                    self._last_error = {"error_id": uuid.uuid4().hex[:12], "target_version": target.model_version,
                                        "message": f"{type(error).__name__}: {str(error)[:200]}",
                                        "occurred_at": _utc_iso(self.wall())}
            elif not current:
                scorer.close()          # 그사이 다른 목표가 왔거나 임대가 끝났다
            else:
                old, self._loaded, self._loading = self._loaded, _Loaded(target, scorer), None
                self._last_error = None
                if old is not None:
                    old.scorer.close()  # 채점 잠금 안에서 닫는다(진행 중 채점과 겹치지 않게)
            self._loaders -= 1
            self._release_gpu_if_idle()   # GPU 메모리를 비운 뒤에만 잠금을 놓는다

    def expire(self) -> bool:
        """임대가 끝났으면 내린다. 실행 중인 적재가 있으면 그 스레드가 끝날 때 잠금을 놓는다. 내렸으면 True."""
        with self._scoring, self._state:
            if self._lease_until > self.clock() or (self._loaded is None and self._loading is None):
                return False
            old, self._loaded, self._loading = self._loaded, None, None
            self._generation += 1
            if old is not None:
                old.scorer.close()      # GPU 메모리를 먼저 비우고 나서 잠금을 놓는다
            self._release_gpu_if_idle()
        return True

    def shutdown(self) -> None:
        with self._state:
            self._lease_until = 0.0
        self.expire()

    # ---- 판정 (T-18) ------------------------------------------------------------------

    def score(self, question: str, evidences: list, wait_seconds: float = 0.0) -> tuple:
        """질문 + 근거 목록 → (적재된 Target, 근거별 점수). 미적재이거나 채점이 밀려 있으면 NotReady."""
        got = self._scoring.acquire(timeout=wait_seconds) if wait_seconds > 0 else self._scoring.acquire(blocking=False)
        if not got:
            raise NotReady("scorer busy")
        try:
            with self._state:
                loaded = self._loaded
                if loaded is None or self.clock() >= self._lease_until:
                    raise NotReady("judge model is not loaded")
            logits = loaded.scorer.score([(question, evidence) for evidence in evidences])
        finally:
            self._scoring.release()
        return loaded.target, [sigmoid(v) for v in logits]

    def judge(self, question: str, candidates: list, top_k: int = 5, wait_seconds: float = 0.0) -> dict:
        """7.4.26 판정. candidates: [{"evidence_id", "text"}] (1~20개, evidence_id 중복 없음은 API가 검사).
        판정 · 선택은 반올림 전 점수로 하고, 응답의 점수만 소수 6자리로 보인다."""
        started = time.perf_counter()
        target, scores = self.score(question, [c["text"] for c in candidates], wait_seconds)
        order = sorted(range(len(candidates)), key=lambda i: -scores[i])
        tau = target.threshold
        max_score = scores[order[0]]
        return {
            "model_version": target.model_version,
            "threshold": tau,
            "decision": "ANSWER" if max_score >= tau else "ESCALATE",
            "max_score": round(max_score, 6),
            "ranked": [{"evidence_id": candidates[i]["evidence_id"], "score": round(scores[i], 6)} for i in order],
            "selected": [candidates[i]["evidence_id"] for i in order if scores[i] >= tau][:top_k],
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    # ---- 상태 (T-19) ------------------------------------------------------------------

    def status(self) -> dict:
        with self._state:
            return self._status_locked()

    def _status_locked(self) -> dict:
        now = self.clock()
        active = self._lease_until > now and (self._loaded is not None or self._loading is not None)
        loaded = self._loaded
        expires_at = _utc_iso(self.wall() + (self._lease_until - now)) if active else None
        return {
            "loaded": loaded is not None and self._lease_until > now,
            "loading": self._loading is not None,
            "expires_at": expires_at,
            "model_version": loaded.target.model_version if loaded else None,
            "threshold": loaded.target.threshold if loaded else None,
            "loading_version": self._loading.model_version if self._loading else None,
            "last_error": dict(self._last_error) if self._last_error else None,
        }
