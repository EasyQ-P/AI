"""7.4.15 fp16 변환 · 7.4.12 · 7.4.13 검증셋 평가: 모듈 계산과 API 흐름(가짜 백엔드로 실제 작업 프로세스 실행)."""

import time
from pathlib import Path

import pytest
from eval_fakes import FakeExportBackend, FakeScorerFactory
from train_fakes import write_dataset

from app.core.config import get_settings
from app.db.models import RegDataset, RegEvaluation, RegJob
from app.jobs import runner as runner_module
from modules.evaluate import evaluate_validation, rates_at, roc_points, select_threshold, sigmoid
from modules.export import export_fp16, measure_latency, p95

KEY = {"X-API-Key": get_settings().trainer_api_key}


# ---- 모듈 ---------------------------------------------------------------------------


def make_checkpoint(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "model.safetensors").write_bytes(b"fp32-weights")
    return path


def test_p95_nearest_rank():
    assert p95(list(range(1, 101))) == 95
    assert p95([5.0]) == 5.0
    assert p95([3, 1, 2]) == 3
    with pytest.raises(ValueError):
        p95([])


def test_export_writes_fp16_and_measures_latency(tmp_path):
    checkpoint = make_checkpoint(tmp_path / "train-0001" / "checkpoint")
    weights = export_fp16(str(checkpoint), tmp_path / "export-0001", backend=FakeExportBackend())
    assert Path(weights).read_bytes() == b"fp16:fp32-weights"
    assert measure_latency(weights, backend=FakeExportBackend()) == 95.0


def test_export_refuses_missing_weights_and_non_empty_output(tmp_path):
    with pytest.raises(FileNotFoundError):
        export_fp16(str(tmp_path), tmp_path / "out", backend=FakeExportBackend())
    checkpoint = make_checkpoint(tmp_path / "ckpt")
    out = tmp_path / "out"
    out.mkdir()
    (out / "old").write_text("x")
    with pytest.raises(FileExistsError):
        export_fp16(str(checkpoint), out, backend=FakeExportBackend())


def test_sigmoid_rates_and_roc_points():
    assert sigmoid(0) == 0.5 and sigmoid(-1000) == 0.0 and sigmoid(1000) == 1.0
    scores, labels = [0.9, 0.8, 0.3, 0.2], [1, 0, 1, 0]
    assert rates_at(scores, labels, 0.8) == (0.5, 0.5)
    points = roc_points(scores, labels)
    assert points[0]["fpr"] == 0.0 and points[0]["tpr"] == 0.0 and points[0]["threshold"] > 0.9
    assert points[-1] == {"fpr": 1.0, "tpr": 1.0, "threshold": 0.2}
    assert len(points) == 5


def test_evaluate_validation_without_drop(tmp_path):
    dataset = write_dataset(tmp_path / "ds")
    factory = FakeScorerFactory()
    report = evaluate_validation(tmp_path, tmp_path, dataset, factory=factory)
    assert report["valid_auc_fp32"] == 1.0 and report["valid_auc_fp16"] == 1.0
    assert report["precision_auc_drop"] == 0.0 and report["precision_ok"] is True
    assert report["threshold"] == pytest.approx(sigmoid(2.0))
    assert report["valid_false_answer_rate"] == 0.0 and report["valid_tpr"] == 1.0
    # 정답 근거가 후보에 없는 답변 가능 질문은 뺀다 → 답변 가능 2 · 이관 대상 2
    assert report["eval_counts"] == {"answerable_in_candidates": 2, "escalation_targets": 2}
    assert [p for _, p, _ in factory.opened] == ["fp32", "fp16"]
    assert all(s.closed for _, _, s in factory.opened)


def test_evaluate_validation_detects_fp16_drop_and_tau_uses_fp16(tmp_path):
    report = evaluate_validation(tmp_path, tmp_path, write_dataset(tmp_path / "ds"),
                                 factory=FakeScorerFactory(flip=True))
    assert report["valid_auc_fp32"] == 1.0
    # 답변 가능 1번의 최고 점수가 이관 대상과 같아짐(동점 0.5) → (1 + 1 + 0.5 + 0.5) / 4
    assert report["valid_auc_fp16"] == 0.75
    assert report["precision_auc_drop"] == 0.25 and report["precision_ok"] is False
    assert report["valid_tpr"] == 0.5  # fp16 점수로 정한 τ에서 답변 가능 2개 중 1개만 답한다


def test_select_threshold_matches_rates():
    scores = [0.95, 0.9, 0.8, 0.7, 0.85] + [0.1] * 9
    labels = [1, 1, 1, 1, 0] + [0] * 9
    tau = select_threshold(scores, labels, 0.04)
    fpr, _ = rates_at(scores, labels, tau)
    assert fpr <= 0.04


# ---- API -----------------------------------------------------------------------------


def wait_done(job_id: str, timeout: float = 60.0) -> RegJob:
    runner = runner_module._runner
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        runner.poll()
        with runner.session_factory() as session:
            job = session.get(RegJob, job_id)
            if job.status not in ("QUEUED", "RUNNING"):
                session.expunge(job)
                return job
        time.sleep(0.1)
    raise AssertionError(f"{job_id} did not finish")


@pytest.fixture
def client(api, tmp_path):
    test_client, factory = api
    handlers = runner_module._runner.handlers
    handlers["train"] = "tests.train_fakes:run_with_fake"
    handlers["export"] = "tests.eval_fakes:run_export_with_fake"
    handlers["eval"] = "tests.eval_fakes:run_eval_with_fake"
    dataset_dir = write_dataset(tmp_path / "ds-v1")
    with factory() as session:
        session.add(RegDataset(
            dataset_version="ds-v1", status="READY", contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version=None, eval_slide_version="es-v1", storage_uri=str(dataset_dir), change_note="test",
        ))
        session.commit()
    return test_client, factory


def train_once(test_client) -> str:
    r = test_client.post("/api/v1/train-jobs", headers=KEY, json={
        "dataset_version": "ds-v1", "auto_pipeline": False, "config_override": {"epochs": 2, "seeds": [42]}})
    job_id = r.json()["data"]["job_id"]
    assert wait_done(job_id).status == "SUCCEEDED"
    return job_id


def test_train_export_evaluate_flow(client):
    test_client, factory = client
    train_id = train_once(test_client)
    # 가짜 학습 백엔드는 weights.json만 쓴다 → 변환 입력이 되도록 model.safetensors를 둔다
    checkpoint = Path(test_client.get(f"/api/v1/train-jobs/{train_id}", headers=KEY).json()["data"]["checkpoint_uri"])
    (checkpoint / "model.safetensors").write_bytes(b"fp32-weights")

    r = test_client.post("/api/v1/export-jobs", headers=KEY, json={"train_job_id": train_id})
    assert r.status_code == 202, r.json()
    export_id = r.json()["data"]["job_id"]
    assert export_id == "export-0001"
    job = wait_done(export_id)
    assert job.status == "SUCCEEDED", job.result
    result = test_client.get(f"/api/v1/jobs/{export_id}", headers=KEY).json()["data"]["result"]
    assert result["latency_p95_ms"] == 95.0
    assert Path(result["model_uri"]) == get_settings().data_root / "exports" / export_id
    assert (Path(result["model_uri"]) / "export_meta.json").exists()
    assert len(result["artifact_sha256"]) == 64 and result["checkpoint_uri"] == str(checkpoint)

    r = test_client.post("/api/v1/evaluations", headers=KEY,
                         json={"target": {"export_job_id": export_id}, "dataset_version": "ds-v1"})
    assert r.status_code == 202, r.json()
    evaluation_id = r.json()["data"]["evaluation_id"]
    assert evaluation_id == "eval-0001"
    assert wait_done(evaluation_id).status == "SUCCEEDED"

    data = test_client.get(f"/api/v1/evaluations/{evaluation_id}", headers=KEY).json()["data"]
    assert data["status"] == "SUCCEEDED"
    assert data["test_set_version"] is None and data["validation_set_version"] == "val-v1"
    assert data["valid_auc_fp32"] == 1.0 and data["valid_auc_fp16"] == 1.0 and data["precision_auc_drop"] == 0.0
    assert data["threshold"] == pytest.approx(0.880797, abs=1e-6)
    assert data["latency_p95_ms"] == 95.0
    assert data["eval_counts"] == {"answerable_in_candidates": 2, "escalation_targets": 2}
    assert data["roc_points"][0]["fpr"] == 0.0
    assert data["roc_auc"] is None and data["baselines"] is None and data["test_use_count"] is None
    with factory() as session:
        assert session.get(RegEvaluation, evaluation_id).target == {"export_job_id": export_id}


@pytest.mark.parametrize(("body", "code"), [
    ({"train_job_id": "train-0099"}, 613),
    ({"train_job_id": "train-0001", "precision": "fp32"}, 603),
])
def test_export_errors(client, body, code):
    assert client[0].post("/api/v1/export-jobs", headers=KEY, json=body).json()["result_code"] == code


def test_export_needs_finished_train_job(client):
    test_client, factory = client
    with factory() as session:
        session.add(RegJob(job_id="train-0001", type="train", status="RUNNING"))
        session.commit()
    r = test_client.post("/api/v1/export-jobs", headers=KEY, json={"train_job_id": "train-0001"})
    assert r.json()["result_code"] == 613


@pytest.mark.parametrize(("body", "code"), [
    ({"target": {}, "dataset_version": "ds-v1"}, 603),
    ({"target": {"export_job_id": "export-0001", "model_version": "judge-v1"}, "dataset_version": "ds-v1"}, 603),
    ({"target": {"model_version": "judge-v1"}, "dataset_version": "ds-v1"}, 600),
    ({"target": {"export_job_id": "export-0099"}, "dataset_version": "ds-v1"}, 613),
    ({"target": {"export_job_id": "export-0001"}, "dataset_version": "ds-v1", "max_fpr": 0}, 603),
])
def test_evaluation_errors(client, body, code):
    assert client[0].post("/api/v1/evaluations", headers=KEY, json=body).json()["result_code"] == code


def test_evaluation_unknown_dataset_is_613(client, tmp_path):
    test_client, factory = client
    with factory() as session:
        session.add(RegJob(job_id="export-0001", type="export", status="SUCCEEDED",
                           result={"model_uri": str(tmp_path), "checkpoint_uri": str(tmp_path)}))
        session.commit()
    r = test_client.post("/api/v1/evaluations", headers=KEY,
                         json={"target": {"export_job_id": "export-0001"}, "dataset_version": "ds-v9"})
    assert r.json()["result_code"] == 613


def test_failed_evaluation_is_607_and_unknown_is_613(client, tmp_path):
    test_client, factory = client
    runner_module._runner.handlers["eval"] = "app.jobs.sample:fail"
    with factory() as session:
        session.add(RegJob(job_id="export-0001", type="export", status="SUCCEEDED",
                           result={"model_uri": str(tmp_path), "checkpoint_uri": str(tmp_path)}))
        session.commit()
    r = test_client.post("/api/v1/evaluations", headers=KEY,
                         json={"target": {"export_job_id": "export-0001"}, "dataset_version": "ds-v1"})
    evaluation_id = r.json()["data"]["evaluation_id"]
    assert wait_done(evaluation_id).status == "FAILED"
    body = test_client.get(f"/api/v1/evaluations/{evaluation_id}", headers=KEY).json()
    assert body["result_code"] == 607 and body["data"]["fault_id"]
    assert test_client.get("/api/v1/evaluations/eval-0099", headers=KEY).json()["result_code"] == 613


def test_finalize_failure_marks_job_failed(client, tmp_path):
    """평가 결과가 비어 있으면 reg_evaluations로 옮길 수 없다 → 조용히 넘기지 않고 FAILED(607 장애 기록)."""
    test_client, factory = client
    runner_module._runner.handlers["eval"] = "app.jobs.sample:steps"  # result에 evaluation이 없다
    with factory() as session:
        session.add(RegJob(job_id="export-0001", type="export", status="SUCCEEDED",
                           result={"model_uri": str(tmp_path), "checkpoint_uri": str(tmp_path)}))
        session.commit()
    r = test_client.post("/api/v1/evaluations", headers=KEY,
                         json={"target": {"export_job_id": "export-0001"}, "dataset_version": "ds-v1"})
    job = wait_done(r.json()["data"]["evaluation_id"])
    assert job.status == "FAILED" and job.fault_id
