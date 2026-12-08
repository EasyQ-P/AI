"""판정 추론: 엔진(임대 · 교체 · 판정)과 API(keepalive · 7.4.26 · 7.4.1)를 가짜 채점기로 확인한다(torch 없음).

API 시험은 8000 → 8001 호출을 실제 추론 앱(app.inference_main)에 그대로 넘기는 가짜 전송으로 잇는다.
"""

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from app import inference_main
from app.core.config import get_settings
from app.db.models import RegDataset, RegDeployment, RegEvaluation, RegFault, RegJob, RegModel, RegTestSet
from app.serving import InferenceClient, set_inference_client
from modules.inference import CHECK_ITEMS, GpuBusy, JudgeEngine, NotReady, Target

KEY = {"X-API-Key": get_settings().trainer_api_key}


# ---- 가짜 채점기 · GPU 잠금 · 시계 ------------------------------------------------------


class FakeScorer:
    def __init__(self, name: str, logits: dict, fail: bool = False):
        self.name, self.logits, self.fail, self.closed = name, logits, fail, False

    def score(self, items):
        if self.fail:
            raise RuntimeError("CUDA out of memory")
        return [float(self.logits.get(evidence, -3.0)) for _, evidence in items]

    def close(self):
        self.closed = True


class FakeFactory:
    """model_dir 이름으로 채점기를 만든다. gate[name]이 있으면 그 Event가 열릴 때까지 적재가 멈춘다."""

    def __init__(self, logits=None):
        self.logits = logits or {}
        self.fail: set = set()
        self.gate: dict = {}
        self.opened: list = []

    def open(self, model_dir, precision):
        assert precision == "fp16"
        name = Path(model_dir).name
        if name in self.gate:
            self.gate[name].wait(5)
        scorer = FakeScorer(name, self.logits, fail=name in self.fail)
        self.opened.append(scorer)
        return scorer


class FakeLock:
    def __init__(self):
        self.owner = None
        self.other = None   # 다른 프로세스가 잡고 있으면 그 이름

    def try_acquire(self, owner):
        if self.other is not None:
            return False
        self.owner = owner
        return True

    def release(self):
        self.owner = None

    def holder(self):
        return self.other


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def target(name, tau=0.5):
    return Target(name, f"/models/{name}", tau)


@pytest.fixture
def engine():
    clock = Clock()
    factory = FakeFactory({"[pos]": 2.0, "[mid]": 0.0})
    lock = FakeLock()
    return JudgeEngine(factory, lock, lease_seconds=300, clock=clock), factory, lock, clock


CANDIDATES = [{"evidence_id": "a", "text": "[mid]"}, {"evidence_id": "b", "text": "[pos]"},
              {"evidence_id": "c", "text": "other"}]


# ---- 엔진 --------------------------------------------------------------------------------


def test_keepalive_loads_in_background_then_judges(engine):
    eng, factory, lock, _ = engine
    with pytest.raises(NotReady):
        eng.judge("q", CANDIDATES)
    first = eng.load_model(target("judge-v1"))
    assert first["loaded"] is False and first["loading"] is True and first["expires_at"] is not None
    wait_for(lambda: eng.status()["loaded"])
    assert lock.owner == "inference:judge-v1"
    assert factory.opened[0].name == "judge-v1"

    result = eng.judge("q", CANDIDATES, top_k=5)
    assert result["model_version"] == "judge-v1" and result["threshold"] == 0.5
    assert [r["evidence_id"] for r in result["ranked"]] == ["b", "a", "c"]
    assert result["max_score"] == pytest.approx(0.880797, abs=1e-6)
    assert result["decision"] == "ANSWER"
    assert result["selected"] == ["b", "a"]          # 0.5 ≥ τ 경계 포함
    assert eng.judge("q", CANDIDATES, top_k=1)["selected"] == ["b"]

    again = eng.load_model(target("judge-v1"))       # 멱등: 다시 올리지 않는다
    assert again["loaded"] is True and len(factory.opened) == 1


def test_escalate_when_max_below_tau(engine):
    eng, _, _, _ = engine
    eng.load_model(target("judge-v1", tau=0.9))
    wait_for(lambda: eng.status()["loaded"])
    result = eng.judge("q", CANDIDATES)
    assert result["decision"] == "ESCALATE" and result["selected"] == []


def test_gpu_busy_blocks_loading_but_not_a_loaded_model(engine):
    eng, _, lock, _ = engine
    lock.other = "job:train-0003"
    with pytest.raises(GpuBusy):
        eng.load_model(target("judge-v1"))
    lock.other = None
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["loaded"])
    lock.other = "job:train-0003"                    # 이미 올라가 있으면 우리가 잠금을 잡고 있다 → 연장만
    assert eng.load_model(target("judge-v1"))["loaded"] is True


def test_lease_expiry_unloads_and_releases_gpu(engine):
    eng, factory, lock, clock = engine
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["loaded"])
    clock.now += 299
    assert eng.expire() is False
    clock.now += 2
    with pytest.raises(NotReady):                    # 만료 뒤에는 감시 스레드가 내리기 전이라도 판정하지 않는다
        eng.judge("q", CANDIDATES)
    assert eng.expire() is True
    assert factory.opened[0].closed and lock.owner is None
    status = eng.status()
    assert status["loaded"] is False and status["expires_at"] is None


def test_swap_keeps_old_model_until_new_one_passes_check(engine):
    eng, factory, _, _ = engine
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["loaded"])
    factory.gate["judge-v2"] = threading.Event()
    status = eng.load_model(target("judge-v2", tau=0.6))
    assert status["loaded"] is True and status["loading"] is True
    assert eng.judge("q", CANDIDATES)["model_version"] == "judge-v1"   # 교체 중에도 기존 모델이 판정
    factory.gate["judge-v2"].set()
    wait_for(lambda: eng.status()["model_version"] == "judge-v2")
    assert eng.judge("q", CANDIDATES)["threshold"] == 0.6
    assert factory.opened[0].closed and not factory.opened[1].closed


def test_failed_swap_keeps_old_model_and_reports_error(engine):
    eng, factory, lock, _ = engine
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["loaded"])
    factory.fail.add("judge-v2")
    eng.load_model(target("judge-v2"))
    wait_for(lambda: eng.status()["last_error"] is not None)
    status = eng.status()
    assert status["model_version"] == "judge-v1" and status["loading"] is False
    assert status["last_error"]["target_version"] == "judge-v2"
    assert "CUDA out of memory" in status["last_error"]["message"]
    assert factory.opened[1].closed and lock.owner == "inference:judge-v1"


def test_failed_first_load_releases_gpu(engine):
    eng, factory, lock, _ = engine
    factory.fail.add("judge-v1")
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["last_error"] is not None)
    assert lock.owner is None and eng.status()["loaded"] is False


def test_late_stale_loader_does_not_override_newer_target(engine):
    eng, factory, _, _ = engine
    factory.gate["judge-v2"] = threading.Event()
    eng.load_model(target("judge-v2"))
    eng.load_model(target("judge-v3"))               # 목표가 바뀜
    wait_for(lambda: eng.status()["model_version"] == "judge-v3")
    factory.gate["judge-v2"].set()
    wait_for(lambda: len(factory.opened) == 2)
    time.sleep(0.05)
    stale = next(s for s in factory.opened if s.name == "judge-v2")
    assert stale.closed and eng.status()["model_version"] == "judge-v3"


def test_lease_ending_during_load_discards_new_model(engine):
    eng, factory, lock, clock = engine
    factory.gate["judge-v1"] = threading.Event()
    eng.load_model(target("judge-v1"))
    clock.now += 301
    assert eng.expire() is True
    assert lock.owner == "inference:judge-v1"       # 적재 스레드가 아직 GPU를 쓰므로 잠금을 놓지 않는다
    factory.gate["judge-v1"].set()
    wait_for(lambda: lock.owner is None)             # 적재가 끝나 버려진 뒤에 놓는다
    assert factory.opened[0].closed and eng.status()["loaded"] is False


def test_returning_to_current_version_cancels_pending_swap(engine):
    eng, factory, lock, _ = engine
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["loaded"])
    factory.gate["judge-v2"] = threading.Event()
    eng.load_model(target("judge-v2"))
    status = eng.load_model(target("judge-v1"))     # 롤백: 다시 v1
    assert status["loading"] is False and status["model_version"] == "judge-v1"
    factory.gate["judge-v2"].set()
    wait_for(lambda: len(factory.opened) == 2)
    wait_for(lambda: factory.opened[1].closed)
    assert eng.status()["model_version"] == "judge-v1" and lock.owner == "inference:judge-v1"


def test_decision_uses_unrounded_score(engine):
    eng, factory, _, _ = engine
    factory.logits["[edge]"] = -2e-6                 # 시그모이드 0.4999995 → 반올림하면 0.5
    eng.load_model(target("judge-v1", tau=0.5))
    wait_for(lambda: eng.status()["loaded"])
    result = eng.judge("q", [{"evidence_id": "e", "text": "[edge]"}])
    assert result["max_score"] == 0.5 and result["decision"] == "ESCALATE" and result["selected"] == []


def test_busy_scorer_answers_not_ready_without_waiting(engine):
    eng, _, _, _ = engine
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["loaded"])
    eng._scoring.acquire()
    try:
        started = time.perf_counter()
        with pytest.raises(NotReady):
            eng.judge("q", CANDIDATES, wait_seconds=0.05)
        assert time.perf_counter() - started < 0.5
    finally:
        eng._scoring.release()


def test_check_items_are_five():
    assert len(CHECK_ITEMS) == 5


def test_check_model_scores_and_unloads_without_touching_serving(engine):
    """배포 전 적재 점검(7.4.22 · 7.4.23): 나란히 올려 채점하고 내린다. 서빙 모델 · 잠금은 그대로."""
    eng, factory, lock, _ = engine
    eng.load_model(target("judge-v1"))
    wait_for(lambda: eng.status()["loaded"])
    result = eng.check_model(target("judge-v2"))
    assert result["model_version"] == "judge-v2" and result["checked_items"] == 5
    assert factory.opened[-1].name == "judge-v2" and factory.opened[-1].closed
    assert eng.status()["model_version"] == "judge-v1" and lock.owner is not None


def test_check_model_failure_and_gpu_busy(engine):
    eng, factory, lock, _ = engine
    factory.fail.add("judge-v2")
    with pytest.raises(ValueError):
        eng.check_model(target("judge-v2"))
    assert lock.owner is None and factory.opened[-1].closed  # 올라간 모델이 없으면 잠금을 놓는다
    lock.other = "job:eval-0002"
    with pytest.raises(GpuBusy):
        eng.check_model(target("judge-v3"))


def test_check_model_is_609_while_keepalive_loads(engine):
    """모델을 셋 이상 올리지 않는다: keepalive 적재 중에는 점검을 받지 않는다."""
    import threading

    eng, factory, _, _ = engine
    factory.gate["judge-v1"] = threading.Event()
    eng.load_model(target("judge-v1"))
    with pytest.raises(GpuBusy):
        eng.check_model(target("judge-v2"))
    factory.gate["judge-v1"].set()
    wait_for(lambda: eng.status()["loaded"])
    assert eng.check_model(target("judge-v2"))["checked_items"] == 5


# ---- API (8000 → 8001) ------------------------------------------------------------------


@pytest.fixture
def served(api, engine, monkeypatch):
    """8000은 테스트 DB, 8001은 가짜 채점기 엔진. 8000의 InferenceClient 호출을 8001 앱으로 넘긴다."""
    client, factory = api
    eng, fake_factory, lock, clock = engine
    monkeypatch.setattr(inference_main, "_engine", eng)
    inner = TestClient(inference_main.app)   # with 없이 → lifespan(실제 GPU 잠금 · 감시 스레드)을 띄우지 않는다
    state = {"down": False}

    def transport(method, url, body, headers, timeout):
        if state["down"]:
            raise OSError("connection refused")
        r = inner.request(method, urlsplit(url).path, content=body, headers=headers)
        return r.status_code, r.content

    set_inference_client(InferenceClient("http://127.0.0.1:8001", get_settings().trainer_api_key, transport))
    yield client, factory, eng, fake_factory, state
    set_inference_client(None)


def deploy(factory, model_dir="/models/judge-v1", mode="CUSTOM"):
    with factory() as session:
        session.add(RegTestSet(test_set_version="test-v1", test_use_count=1))
        session.flush()
        session.add(RegDataset(
            dataset_version="ds-v1", status="READY", contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version="test-v1", eval_slide_version="es-v1", storage_uri="/x", change_note="t",
            created_at=datetime(2026, 11, 30, tzinfo=timezone.utc)))
        session.flush()
        session.add(RegEvaluation(evaluation_id="eval-0001", target={"export_job_id": "export-0001"},
                                  dataset_version="ds-v1", validation_set_version="val-v1",
                                  test_set_version="test-v1", retrieval_config_version="rc-v1", threshold=0.5))
        session.flush()
        session.add(RegModel(model_version="judge-v1", dataset_version="ds-v1", evaluation_id="eval-0001",
                             artifact_uri=model_dir, manifest={}, threshold=0.5, deployable=True))
        session.flush()
        if mode == "CUSTOM":
            session.add(RegDeployment(mode="CUSTOM", serving_version="judge-v1", threshold=0.5, operation="SWITCH"))
        else:
            session.add(RegDeployment(mode="LLM_ONLY", operation="SWITCH"))
        session.commit()


def judgment(**override):
    body = {"request_id": "q-1", "question": "역전파가 뭐예요?", "top_k": 5, "candidates": [
        {"evidence_id": "a", "evidence_type": "DOCUMENT", "text": "[mid]"},
        {"evidence_id": "b", "evidence_type": "TRANSCRIPT", "text": "[pos]"},
    ]}
    body.update(override)
    return body


def test_no_deployment_keepalive_does_not_load_and_judgments_611(served):
    client, _, eng, _, _ = served
    r = client.post("/api/v1/judge-model/keepalive", headers=KEY)
    assert r.status_code == 200
    assert r.json()["data"] == {"loaded": False, "loading": False, "expires_at": None}
    assert eng.status()["loading"] is False
    r = client.post("/api/v1/judgments", headers=KEY, json=judgment())
    assert (r.status_code, r.json()["result_code"]) == (503, 611)


def test_llm_only_mode_is_611(served):
    client, factory, _, _, _ = served
    deploy(factory, mode="LLM_ONLY")
    r = client.post("/api/v1/judgments", headers=KEY, json=judgment())
    assert (r.status_code, r.json()["result_code"]) == (503, 611)


def test_keepalive_load_then_judge_and_health(served):
    client, factory, eng, _, _ = served
    deploy(factory)
    assert client.get("/api/v1/health", headers=KEY).json()["data"]["model_loaded"] is False
    r = client.post("/api/v1/judgments", headers=KEY, json=judgment())
    assert (r.status_code, r.json()["result_code"]) == (503, 611)          # 아직 안 올라감 → 바로 611

    data = client.post("/api/v1/judge-model/keepalive", headers=KEY).json()["data"]
    assert set(data) == {"loaded", "loading", "expires_at"} and data["expires_at"].endswith("+00:00")
    wait_for(lambda: eng.status()["loaded"])
    assert client.post("/api/v1/judge-model/keepalive", headers=KEY).json()["data"]["loaded"] is True
    health = client.get("/api/v1/health", headers=KEY).json()["data"]
    assert (health["mode"], health["serving_version"], health["model_loaded"]) == ("CUSTOM", "judge-v1", True)

    r = client.post("/api/v1/judgments", headers=KEY, json=judgment())
    assert r.status_code == 200, r.json()
    data = r.json()["data"]
    assert set(data) == {"model_version", "threshold", "decision", "max_score", "ranked", "selected", "latency_ms"}
    assert data["model_version"] == "judge-v1" and data["decision"] == "ANSWER"
    assert data["selected"] == ["b", "a"] and isinstance(data["latency_ms"], int)


@pytest.mark.parametrize("override", [
    {"candidates": []},
    {"candidates": [{"evidence_id": str(i), "evidence_type": "DOCUMENT", "text": "x"} for i in range(21)]},
    {"candidates": [{"evidence_id": "a", "evidence_type": "DOCUMENT", "text": "x"},
                    {"evidence_id": "a", "evidence_type": "TRANSCRIPT", "text": "y"}]},
    {"candidates": [{"evidence_id": "a", "evidence_type": "SLIDE", "text": "x"}]},
    {"top_k": 0},
    {"question": ""},
])
def test_judgment_input_errors_are_603(served, override):
    client, factory, _, _, _ = served
    deploy(factory)
    r = client.post("/api/v1/judgments", headers=KEY, json=judgment(**override))
    assert (r.status_code, r.json()["result_code"]) == (400, 603)


def test_inference_process_down(served):
    client, factory, _, _, state = served
    deploy(factory)
    state["down"] = True
    r = client.post("/api/v1/judgments", headers=KEY, json=judgment())
    assert (r.status_code, r.json()["result_code"]) == (503, 611)
    r = client.post("/api/v1/judge-model/keepalive", headers=KEY)
    assert r.json()["result_code"] == 600
    assert client.get("/api/v1/health", headers=KEY).json()["data"]["model_loaded"] is False


def test_keepalive_609_while_gpu_job_runs(served):
    client, factory, eng, _, _ = served
    deploy(factory)
    with factory() as session:
        session.add(RegJob(job_id="train-0001", type="train", status="RUNNING"))
        session.commit()
    r = client.post("/api/v1/judge-model/keepalive", headers=KEY)
    assert (r.status_code, r.json()["result_code"]) == (409, 609)
    assert eng.status()["loading"] is False


def test_keepalive_609_when_gpu_lock_held_elsewhere(served, engine):
    client, factory, _, _, _ = served
    deploy(factory)
    engine[2].other = "job:export-0002"
    r = client.post("/api/v1/judge-model/keepalive", headers=KEY)
    assert (r.status_code, r.json()["result_code"]) == (409, 609)


def test_load_failure_recorded_once_as_605(served, monkeypatch):
    from app.api import judgments as judgments_api

    monkeypatch.setattr(judgments_api, "_recorded_load_errors", set())
    client, factory, eng, fake_factory, _ = served
    deploy(factory)
    fake_factory.fail.add("judge-v1")
    for attempt in range(1, 4):   # 실패가 이어져 keepalive마다 다시 시도해도 기록은 한 번
        client.post("/api/v1/judge-model/keepalive", headers=KEY)
        wait_for(lambda n=attempt: len(fake_factory.opened) == n and eng.status()["loading"] is False)
    client.post("/api/v1/judge-model/keepalive", headers=KEY)
    with factory() as session:
        faults = session.query(RegFault).filter(RegFault.code == 605).all()
    assert len(faults) == 1
    assert faults[0].module == "inference" and "judge-v1" in faults[0].message


def test_internal_routes_need_api_key():
    r = TestClient(inference_main.app).get("/internal/health")
    assert r.status_code == 401


def test_inference_process_lifespan_uses_real_gpu_lock(monkeypatch):
    """실제 시작 경로(build_engine: 설정 · GPU 잠금 · 채점기 불러오기)와 종료 시 잠금 해제."""
    from app.core.gpu_lock import GpuLock, gpu_lock_path

    monkeypatch.setenv("INFERENCE_SCORER", "test_inference:FakeFactory")
    monkeypatch.setattr(inference_main, "_engine", None)
    lock = GpuLock(gpu_lock_path(get_settings().data_root))
    with TestClient(inference_main.app) as inner:
        r = inner.post("/internal/keepalive", headers=KEY,
                       json={"model_version": "judge-v1", "model_dir": "/models/judge-v1", "threshold": 0.5})
        assert r.status_code == 200
        wait_for(lambda: inner.get("/internal/health", headers=KEY).json()["data"]["loaded"])
        assert lock.holder() == "inference:judge-v1"
        r = inner.post("/internal/score", headers=KEY,
                       json={"question": "q", "candidates": [{"evidence_id": "a", "text": "x"}]})
        assert r.json()["data"]["decision"] == "ESCALATE"
    assert lock.holder() is None
    monkeypatch.setattr(inference_main, "_engine", None)
