"""7.4.16 등록 · 7.4.14 비교 · 7.4.22 전환 · 7.4.23 롤백. 작업은 돌리지 않고 레지스트리 행을 직접 만든다."""

import json
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.db.models import RegDataset, RegDeployment, RegEvaluation, RegJob, RegModel, RegTestSet
from app.serving import InferenceClient, set_inference_client
from modules.export import sha256_file

KEY = {"X-API-Key": get_settings().trainer_api_key}
GOOD = {"roc_auc": {"value": 0.9, "ci_low": 0.87, "ci_high": 0.93},
        "false_answer_rate": {"value": 0.04, "ci_low": 0.02, "ci_high": 0.06},
        "tpr": {"value": 0.6, "ci_low": 0.53, "ci_high": 0.67},
        "precision_auc_drop": 0.002, "latency_p95_ms": 95.0, "max_fpr": 0.04}
BASELINES = [{"evaluator": "SIMILARITY", "roc_auc": 0.7}, {"evaluator": "PRETRAINED", "roc_auc": 0.75},
             {"evaluator": "SONNET_ONLY", "roc_auc": 0.8, "threshold": 70}]
LLM_ONLY = {"threshold": 70, "llm_model_id": "claude-sonnet-5-5", "llm_prompt_version": "llm-only-v1"}


class FakeInference:
    def __init__(self):
        self.code = 200
        self.calls: list = []

    def __call__(self, method, url, body, headers, timeout):
        self.calls.append((url.rsplit("/", 1)[-1], json.loads(body) if body else None))
        data = {"model_version": "x", "checked_items": 5} if self.code == 200 else None
        return self.code, json.dumps({"result_code": self.code, "result_msg": "fail" if self.code != 200 else "",
                                      "data": data}).encode()


@pytest.fixture
def reg(api, tmp_path, monkeypatch):
    test_client, factory = api
    monkeypatch.setattr(get_settings(), "data_root", tmp_path / "data")
    inference = FakeInference()
    set_inference_client(InferenceClient("http://127.0.0.1:8001", "k", transport=inference))
    with factory() as session:
        session.add(RegTestSet(test_set_version="test-v1"))
        session.flush()
        session.add(RegDataset(
            dataset_version="ds-v2", status="READY", contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version="test-v1", eval_slide_version="es-v1", storage_uri=str(tmp_path), change_note="t"))
        session.commit()
    yield test_client, factory, inference, tmp_path
    set_inference_client(None)


def add_evaluation(factory, tmp_path, n: int, metrics=None, baselines=BASELINES, test_set="test-v1",
                   llm_only=LLM_ONLY) -> str:
    """export-000n(변환본 폴더 · 체크포인트 train_meta.json) + eval-000n(SUCCEEDED)."""
    export_dir = tmp_path / "data" / "exports" / f"export-{n:04d}"
    export_dir.mkdir(parents=True)
    (export_dir / "model.safetensors").write_bytes(f"fp16-{n}".encode())
    (export_dir / "config.json").write_text("{}", encoding="utf-8")
    checkpoint = tmp_path / f"ckpt-{n}"
    checkpoint.mkdir()
    (checkpoint / "train_meta.json").write_text(json.dumps({"dataset_version": "ds-v2"}), encoding="utf-8")
    eval_id = f"eval-{n:04d}"
    with factory() as session:
        session.add(RegJob(job_id=f"export-{n:04d}", type="export", status="SUCCEEDED", result={
            "model_uri": str(export_dir), "checkpoint_uri": str(checkpoint), "latency_p95_ms": 95.0,
            "artifact_sha256": sha256_file(export_dir / "model.safetensors"), "train_job_id": f"train-{n:04d}"}))
        session.add(RegJob(job_id=eval_id, type="eval", status="SUCCEEDED"))
        session.add(RegEvaluation(
            evaluation_id=eval_id, target={"export_job_id": f"export-{n:04d}"}, dataset_version="ds-v2",
            validation_set_version="val-v1", test_set_version=test_set, retrieval_config_version="rc-v1",
            threshold=0.8 + n / 100, metrics=dict(GOOD if metrics is None else metrics), baselines=baselines,
            llm_only=llm_only, roc_points=[]))
        session.commit()
    return eval_id


def register(client, eval_id):
    return client.post("/api/v1/models", headers=KEY, json={"evaluation_id": eval_id, "memo": "m"}).json()


def test_register_builds_package_and_counts_test_use(reg):
    client, factory, _, tmp_path = reg
    body = register(client, add_evaluation(factory, tmp_path, 1))
    assert body["result_code"] == 200, body
    data = body["data"]
    assert data["model_version"] == "judge-v1" and data["deployable"] is True and data["compared_with"] is None
    package = Path(data["artifact_uri"])
    assert package == tmp_path / "data" / "models" / "judge-v1"
    assert (package / "model.safetensors").read_bytes() == b"fp16-1"
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["metrics"]["roc_auc"] == 0.9 and manifest["test_use_count"] == 1
    assert manifest["format"] == "pytorch-fp16" and manifest["dataset_version"] == "ds-v2"
    assert register(client, "eval-0001")["result_code"] == 610  # 같은 평가로 두 번 등록하지 않는다
    with factory() as session:
        assert session.get(RegTestSet, "test-v1").test_use_count == 1
    # 목록 · 상세(7.4.17 · 7.4.18)가 manifest 지표를 읽는다
    item = client.get("/api/v1/models", headers=KEY).json()["data"]["models"][0]
    assert item["roc_auc"] == 0.9 and item["latency_p95_ms"] == 95.0 and item["test_set_version"] == "test-v1"


@pytest.mark.parametrize(("metrics", "baselines", "test_set", "item"), [
    ({**GOOD, "roc_auc": {"value": 0.84}}, BASELINES, "test-v1", "roc_auc 0.84"),
    ({**GOOD, "false_answer_rate": {"value": 0.06}}, BASELINES, "test-v1", "false_answer_rate"),
    ({**GOOD, "tpr": {"value": 0.4}}, BASELINES, "test-v1", "tpr"),
    ({**GOOD, "precision_auc_drop": 0.02}, BASELINES, "test-v1", "precision_auc_drop"),
    ({**GOOD, "latency_p95_ms": 600.0}, BASELINES, "test-v1", "latency_p95_ms"),
    ({**GOOD, "max_fpr": 0.5}, BASELINES, "test-v1", "max_fpr"),
    (GOOD, BASELINES[:2], "test-v1", "baseline SONNET_ONLY missing"),
    (GOOD, [{**BASELINES[0], "roc_auc": 0.95}] + BASELINES[1:], "test-v1", "baseline SIMILARITY"),
    (GOOD, BASELINES, None, "test_set"),
])
def test_register_held_615_still_counts_test_use(reg, metrics, baselines, test_set, item):
    client, factory, _, tmp_path = reg
    body = register(client, add_evaluation(factory, tmp_path, 1, metrics, baselines, test_set))
    assert body["result_code"] == 615 and item in body["result_msg"]
    with factory() as session:
        evaluation = session.get(RegEvaluation, "eval-0001")
        expected = 1 if test_set else 0
        assert session.get(RegTestSet, "test-v1").test_use_count == expected
        assert evaluation.test_use_count == (1 if test_set else None)
        assert session.get(RegModel, "judge-v1") is None
    assert not (tmp_path / "data" / "models" / "judge-v1").exists()
    if test_set:  # 같은 평가로 다시 판단해도 횟수는 그대로
        register(client, "eval-0001")
        with factory() as session:
            assert session.get(RegTestSet, "test-v1").test_use_count == 1


def test_switch_rollback_and_compare(reg):
    client, factory, inference, tmp_path = reg
    register(client, add_evaluation(factory, tmp_path, 1))
    r = client.put("/api/v1/deployment", headers=KEY, json={"model_version": "judge-v1", "reason": "첫 배포"}).json()
    assert r["result_code"] == 200, r
    assert r["data"] == {"mode": "CUSTOM", "serving_version": "judge-v1", "previous_version": None,
                         "threshold": 0.81, "llm_only_threshold": 70.0, "llm_model_id": "claude-sonnet-5-5",
                         "llm_prompt_version": "llm-only-v1"}
    assert inference.calls[-1][0] == "check" and inference.calls[-1][1]["model_version"] == "judge-v1"
    assert client.get("/api/v1/deployment", headers=KEY).json()["data"]["serving_version"] == "judge-v1"
    # 서빙 중인 버전을 다시 보내면 τ 변경으로 본다: 사유가 없으면 603
    assert client.put("/api/v1/deployment", headers=KEY,
                      json={"model_version": "judge-v1"}).json()["result_code"] == 603

    # judge-v2: AUC가 낮아 배포 불가(등록은 됨)
    weaker = {**GOOD, "roc_auc": {"value": 0.86}}
    body = register(client, add_evaluation(factory, tmp_path, 2, weaker))
    assert body["data"]["deployable"] is False and body["data"]["compared_with"] == "judge-v1"
    cmp = client.post("/api/v1/comparisons", headers=KEY,
                      json={"base_version": "judge-v1", "candidate_version": "judge-v2"}).json()["data"]
    assert cmp["deployable"] is False and "base 0.9" in cmp["reason"] and cmp["test_set_version"] == "test-v1"
    assert client.put("/api/v1/deployment", headers=KEY,
                      json={"model_version": "judge-v2"}).json()["result_code"] == 614

    # judge-v3: 더 좋음 → 전환. 8001 점검 실패면 605이고 설정은 그대로
    body = register(client, add_evaluation(factory, tmp_path, 3, {**GOOD, "roc_auc": {"value": 0.93}}))
    assert body["data"]["deployable"] is True
    inference.code = 605
    assert client.put("/api/v1/deployment", headers=KEY,
                      json={"model_version": "judge-v3"}).json()["result_code"] == 605
    inference.code = 609
    assert client.put("/api/v1/deployment", headers=KEY,
                      json={"model_version": "judge-v3"}).json()["result_code"] == 609
    inference.code = 200
    r = client.put("/api/v1/deployment", headers=KEY, json={"model_version": "judge-v3"}).json()
    assert r["data"]["serving_version"] == "judge-v3" and r["data"]["previous_version"] == "judge-v1"

    # 롤백: previous → judge-v1, LLM_ONLY, 그리고 서빙했던 judge-v3로 복귀
    r = client.post("/api/v1/rollbacks", headers=KEY, json={"target": "previous", "reason": "철회 증가"}).json()
    assert r["data"]["serving_version"] == "judge-v1" and r["data"]["previous_version"] == "judge-v3"
    r = client.post("/api/v1/rollbacks", headers=KEY, json={"target": "LLM_ONLY"}).json()
    assert r["data"]["mode"] == "LLM_ONLY" and r["data"]["serving_version"] is None
    assert r["data"]["llm_only_threshold"] == 70.0 and r["data"]["previous_version"] == "judge-v1"
    assert client.post("/api/v1/rollbacks", headers=KEY,
                       json={"target": "judge-v2"}).json()["result_code"] == 610  # 서빙 이력 없음
    r = client.post("/api/v1/rollbacks", headers=KEY, json={"target": "judge-v3"}).json()
    assert r["data"]["mode"] == "CUSTOM" and r["data"]["serving_version"] == "judge-v3"
    assert client.post("/api/v1/rollbacks", headers=KEY,
                       json={"target": "judge-v3"}).json()["result_code"] == 610  # 이미 서빙 중
    with factory() as session:
        ops = [d.operation for d in session.query(RegDeployment).order_by(RegDeployment.deployment_seq)]
        assert ops == ["SWITCH", "SWITCH", "ROLLBACK", "ROLLBACK", "ROLLBACK"]
        assert session.get(RegModel, "judge-v3").served_before is True
    log = (tmp_path / "data" / "logs").glob("trainer-*.jsonl")  # API 요청 로그는 DATA_ROOT/logs
    events = [json.loads(line)["event"] for f in log for line in f.read_text(encoding="utf-8").splitlines()]
    assert events.count("deployment.switched") == 2 and events.count("model.registered") == 3


def test_compare_without_base_evaluation_on_test_set(reg):
    client, factory, _, tmp_path = reg
    register(client, add_evaluation(factory, tmp_path, 1))
    with factory() as session:
        session.add(RegTestSet(test_set_version="test-v2"))
        session.commit()
    cmp = client.post("/api/v1/comparisons", headers=KEY, json={
        "base_version": "judge-v1", "candidate_version": "judge-v1", "test_set_version": "test-v2"}).json()
    assert cmp["data"]["deployable"] is False and "evaluate first" in cmp["data"]["reason"]
    assert client.post("/api/v1/comparisons", headers=KEY, json={
        "base_version": "judge-v9", "candidate_version": "judge-v1"}).json()["result_code"] == 613


def test_reevaluated_export_counts_test_use_once_and_registers_once(reg):
    """같은 변환본을 다시 평가(베이스라인을 붙인 재평가 등)해도 시험셋 사용 횟수는 한 번, 등록도 한 번."""
    client, factory, _, tmp_path = reg
    add_evaluation(factory, tmp_path, 1, baselines=BASELINES[:2])         # ③ 없음 → 615, 횟수 1
    assert register(client, "eval-0001")["result_code"] == 615
    with factory() as session:
        session.add(RegJob(job_id="eval-0002", type="eval", status="SUCCEEDED"))
        session.add(RegEvaluation(
            evaluation_id="eval-0002", target={"export_job_id": "export-0001"}, dataset_version="ds-v2",
            validation_set_version="val-v1", test_set_version="test-v1", retrieval_config_version="rc-v1",
            threshold=0.81, metrics=dict(GOOD), baselines=BASELINES, llm_only=LLM_ONLY, roc_points=[]))
        session.commit()
    assert register(client, "eval-0002")["result_code"] == 200
    with factory() as session:
        assert session.get(RegTestSet, "test-v1").test_use_count == 1
        assert session.get(RegEvaluation, "eval-0002").test_use_count == 1
    assert register(client, "eval-0001")["result_code"] == 610  # 같은 가중치 중복 등록 안 함


def test_rollback_previous_without_history_is_610(reg):
    client, *_ = reg
    assert client.post("/api/v1/rollbacks", headers=KEY, json={"target": "previous"}).json()["result_code"] == 610


def test_change_threshold_of_serving_version(reg):
    """design-changes 22번: 서빙 중인 버전의 τ만 바꾼다(비교 · 적재 점검 없음). 빼면 평가 τ로 되돌린다."""
    client, factory, inference, tmp_path = reg
    register(client, add_evaluation(factory, tmp_path, 1))
    register(client, add_evaluation(factory, tmp_path, 2, {**GOOD, "roc_auc": {"value": 0.93}}))
    client.put("/api/v1/deployment", headers=KEY, json={"model_version": "judge-v1"})
    client.put("/api/v1/deployment", headers=KEY, json={"model_version": "judge-v2"})
    checks = len(inference.calls)

    r = client.put("/api/v1/deployment", headers=KEY,
                   json={"model_version": "judge-v2", "threshold": 0.5, "reason": "시스템 오답률 기준"}).json()
    assert r["result_code"] == 200, r
    assert r["data"]["threshold"] == 0.5 and r["data"]["serving_version"] == "judge-v2"
    assert r["data"]["previous_version"] == "judge-v1" and r["data"]["llm_only_threshold"] == 70.0
    assert len(inference.calls) == checks  # 같은 가중치라 8001 점검을 하지 않는다
    assert client.get("/api/v1/deployment", headers=KEY).json()["data"]["threshold"] == 0.5

    # 범위 밖 · 사유 없음 · 서빙 중이 아닌 버전에 τ
    assert client.put("/api/v1/deployment", headers=KEY, json={
        "model_version": "judge-v2", "threshold": 1.5, "reason": "x"}).json()["result_code"] == 603
    assert client.put("/api/v1/deployment", headers=KEY, json={
        "model_version": "judge-v2", "threshold": 0.6, "reason": " "}).json()["result_code"] == 603
    assert client.put("/api/v1/deployment", headers=KEY, json={
        "model_version": "judge-v1", "threshold": 0.6, "reason": "x"}).json()["result_code"] == 610

    # threshold를 빼면 평가 τ로 되돌린다
    r = client.put("/api/v1/deployment", headers=KEY,
                   json={"model_version": "judge-v2", "reason": "되돌림"}).json()
    assert r["data"]["threshold"] == pytest.approx(0.82) and r["data"]["previous_version"] == "judge-v1"
    # 롤백은 그 버전 평가 τ를 쓴다
    r = client.post("/api/v1/rollbacks", headers=KEY, json={"target": "previous"}).json()
    assert r["data"]["serving_version"] == "judge-v1" and r["data"]["threshold"] == 0.81
    with factory() as session:
        rows = session.query(RegDeployment).order_by(RegDeployment.deployment_seq).all()
        assert [(d.operation, round(d.threshold, 2)) for d in rows] == [
            ("SWITCH", 0.81), ("SWITCH", 0.82), ("SWITCH", 0.5), ("SWITCH", 0.82), ("ROLLBACK", 0.81)]
