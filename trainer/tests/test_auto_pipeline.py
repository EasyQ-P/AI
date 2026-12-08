"""7.4.7 auto_pipeline: 학습 → fp16 변환 → 평가 → 등록 조건 확인 → 등록 → 비교.

가짜 백엔드로 실제 작업 프로세스를 돌린다.
"""

import json

import pytest
from test_export_eval import KEY, wait_done
from train_fakes import TEST_ROWS, make_test_row, write_dataset

from app.core.config import get_settings
from app.db.models import RegDataset, RegEvaluation, RegJob, RegModel, RegTestSet
from app.jobs import runner as runner_module
from modules.train import DEFAULT_CONFIG

# 답변 가능 질문엔 모두 [pos] 후보, 이관 대상엔 없음 → AUC 1.0 · 오답 즉답 0 · TPR 1.0(등록 조건 통과)
GOOD_TEST_ROWS = [
    make_test_row("t1", "ANSWERABLE", "HUMAN", pos_at=1, gold_at=1),
    make_test_row("t2", "ANSWERABLE", "STUDENT", pos_at=1, gold_at=1),
    make_test_row("t5", "INSUFFICIENT_EVIDENCE", "HUMAN"),
    make_test_row("t7", "INSUFFICIENT_EVIDENCE", "STUDENT"),
]
# 같은 검증 · 시험셋의 이전 평가에 있는 베이스라인 3종(재사용된다, ②를 GPU로 다시 재지 않는다)
PREVIOUS_BASELINES = [
    {"evaluator": "SIMILARITY", "roc_auc": 0.6, "threshold": 0.5, "max_fpr": 0.04, "config": {}},
    {"evaluator": "PRETRAINED", "roc_auc": 0.5, "threshold": 0.5, "max_fpr": 0.04,
     "config": {"base_model": DEFAULT_CONFIG["base_model"]}},
    {"evaluator": "SONNET_ONLY", "roc_auc": 0.7, "threshold": 70, "max_fpr": 0.04,
     "config": {"llm_model_id": "claude-sonnet-5-5", "llm_prompt_version": "llm-only-v1"}},
]


def write_test(dataset_dir, rows) -> None:
    (dataset_dir / "test.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


@pytest.fixture
def pipe(api, tmp_path, monkeypatch):
    test_client, factory = api
    monkeypatch.setattr(get_settings(), "data_root", tmp_path / "data")
    runner_module._runner.handlers["train"] = "tests.train_fakes:run_pipeline_with_fake"
    dataset_dir = write_dataset(tmp_path / "ds-v1")
    write_test(dataset_dir, GOOD_TEST_ROWS)
    with factory() as session:
        session.add(RegTestSet(test_set_version="test-v1"))
        session.flush()
        session.add(RegDataset(
            dataset_version="ds-v1", status="READY", contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version="test-v1", eval_slide_version="es-v1", storage_uri=str(dataset_dir), change_note="t"))
        session.flush()
        session.add(RegJob(job_id="export-0001", type="export", status="SUCCEEDED", result={}))
        session.add(RegJob(job_id="eval-0001", type="eval", status="SUCCEEDED"))
        session.add(RegEvaluation(
            evaluation_id="eval-0001", target={"export_job_id": "export-0001"}, dataset_version="ds-v1",
            validation_set_version="val-v1", test_set_version="test-v1", retrieval_config_version="rc-v1",
            baselines=PREVIOUS_BASELINES))
        session.commit()
    return test_client, factory, dataset_dir


def start(client, **extra) -> str:
    r = client.post("/api/v1/train-jobs", headers=KEY, json={
        "dataset_version": "ds-v1", "config_override": {"epochs": 2, "seeds": [42]}, "memo": "auto", **extra})
    assert r.status_code == 202, r.json()
    job_id = r.json()["data"]["job_id"]
    wait_done(job_id)
    return job_id


def train_view(client, job_id: str) -> dict:
    return client.get(f"/api/v1/train-jobs/{job_id}", headers=KEY).json()["data"]


def test_pipeline_registers_and_compares(pipe):
    client, factory, _ = pipe
    job_id = start(client)
    data = train_view(client, job_id)
    assert data["status"] == "SUCCEEDED", data
    assert data["stage"] == "register" and data["hold_reason"] is None and data["progress"] == 1.0
    assert data["export_job_id"] == "export-0002" and data["evaluation_id"] == "eval-0002"
    assert data["model_version"] == "judge-v1" and data["deployable"] is True
    assert data["curve"] and data["checkpoint_uri"]
    metrics = data["metrics"]
    assert metrics["roc_auc"]["value"] == 1.0 and metrics["false_answer_rate"]["value"] == 0.0
    assert metrics["precision_auc_drop"] == 0.0 and metrics["latency_p95_ms"] == 95.0
    assert metrics["threshold"] == pytest.approx(0.880797, abs=1e-6) and metrics["test_use_count"] == 1
    assert [b["evaluator"] for b in metrics["baselines"]] == ["SIMILARITY", "PRETRAINED", "SONNET_ONLY"]
    assert all(b["reused_from"] == "eval-0001" for b in metrics["baselines"])

    export = client.get("/api/v1/jobs/export-0002", headers=KEY).json()["data"]
    assert export["status"] == "SUCCEEDED"
    assert export["result"]["model_uri"] == str(get_settings().data_root / "exports" / "export-0002")
    assert export["result"]["train_job_id"] == job_id
    evaluation = client.get("/api/v1/evaluations/eval-0002", headers=KEY).json()["data"]
    assert evaluation["status"] == "SUCCEEDED" and evaluation["target"] == {"export_job_id": "export-0002"}
    assert evaluation["test_set_version"] == "test-v1" and evaluation["test_use_count"] == 1
    assert (get_settings().data_root / "evaluations" / "eval-0002.json").is_file()
    eval_job = client.get("/api/v1/jobs/eval-0002", headers=KEY).json()["data"]
    assert "evaluation" in eval_job["result"]  # 7.4.12 평가 작업과 같은 형식
    with factory() as session:
        model = session.get(RegModel, "judge-v1")
        assert model.evaluation_id == "eval-0002" and model.memo == "auto"
        assert model.manifest["train_job_id"] == job_id
        assert session.get(RegTestSet, "test-v1").test_use_count == 1
    assert (get_settings().data_root / "models" / "judge-v1" / "manifest.json").is_file()


def test_precision_drop_holds_before_registration(pipe):
    client, factory, _ = pipe
    runner_module._runner.handlers["train"] = "tests.train_fakes:run_pipeline_with_flip"
    data = train_view(client, start(client))
    assert data["status"] == "HELD" and data["hold_reason"] == "precision_drop" and data["stage"] == "eval"
    assert data["model_version"] is None and data["deployable"] is None
    assert data["metrics"]["precision_auc_drop"] == 0.25 and data["metrics"]["test_use_count"] is None
    with factory() as session:
        assert session.get(RegJob, "export-0002").status == "SUCCEEDED"
        assert session.get(RegJob, "eval-0002").status == "SUCCEEDED"
        assert session.get(RegTestSet, "test-v1").test_use_count == 0  # 등록 조건 확인 전에 멈췄다
        assert session.get(RegModel, "judge-v1") is None


def test_below_target_holds_and_counts_test_use(pipe):
    client, factory, dataset_dir = pipe
    write_test(dataset_dir, TEST_ROWS)  # AUC 5/6 · 오답 즉답 1/3 → 미달
    data = train_view(client, start(client))
    assert data["status"] == "HELD" and data["hold_reason"] == "below_target" and data["stage"] == "register"
    assert data["model_version"] is None and data["deployable"] is None
    assert data["metrics"]["test_use_count"] == 1
    with factory() as session:
        job = session.get(RegJob, data["job_id"])
        assert any("roc_auc" in f for f in job.result["hold_failures"])
        assert session.get(RegTestSet, "test-v1").test_use_count == 1
        assert session.get(RegModel, "judge-v1") is None
        assert job.fault_id is None


def test_failure_in_export_records_stage_job(pipe):
    client, factory, _ = pipe
    runner_module._runner.handlers["train"] = "tests.train_fakes:run_pipeline_export_fails"
    data = train_view(client, start(client))
    assert data["status"] == "FAILED" and data["stage"] == "export" and data["error_code"] == 604
    with factory() as session:
        assert session.get(RegJob, "export-0002").status == "FAILED"  # 번호가 쓰였으니 행을 남긴다
        assert session.get(RegJob, "eval-0002") is None
    # 다음 변환은 다음 번호를 받는다(남은 폴더와 겹치지 않는다)
    with factory() as session:
        assert runner_module.JobRunner.next_job_id(session, "export") == "export-0003"


def test_cancel_stops_pipeline(pipe):
    client, factory, _ = pipe
    r = client.post("/api/v1/train-jobs", headers=KEY, json={
        "dataset_version": "ds-v1", "config_override": {"epochs": 2, "seeds": [42]}})
    job_id = r.json()["data"]["job_id"]
    client.delete(f"/api/v1/train-jobs/{job_id}", headers=KEY)
    wait_done(job_id)
    data = train_view(client, job_id)
    assert data["status"] == "CANCELLED" and data["model_version"] is None
    with factory() as session:
        assert session.get(RegJob, "export-0002") is None


def test_pipeline_false_keeps_checkpoint_only(pipe):
    client, factory, _ = pipe
    data = train_view(client, start(client, auto_pipeline=False))
    assert data["status"] == "SUCCEEDED" and data["stage"] == "train"
    assert data["export_job_id"] is None and data["metrics"] is None
    with factory() as session:
        assert session.get(RegJob, "export-0002") is None
