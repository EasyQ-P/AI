"""7.4.7~7.4.11 학습 API: 기본 파라미터 조회 · 수정, 학습 제출 · 조회 · 중단(가짜 백엔드로 실제 작업 프로세스 실행)."""

import time
from pathlib import Path

import pytest
from sqlalchemy import func, select
from train_fakes import write_dataset

from app.core.config import get_settings
from app.db.models import RegDataset, RegJob, RegTestSet, RegTrainConfig
from app.jobs import runner as runner_module
from modules.train import DEFAULT_CONFIG

KEY = {"X-API-Key": get_settings().trainer_api_key}
FAKE_HANDLER = "tests.train_fakes:run_with_fake"


def add_dataset(factory, version: str, storage: Path, with_test: bool = True, status: str = "READY") -> None:
    with factory() as session:
        test_version = None
        if with_test:
            test_version = f"test-{version}"
            session.add(RegTestSet(test_set_version=test_version))
            session.flush()
        session.add(RegDataset(
            dataset_version=version, status=status, contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version=test_version, eval_slide_version="es-v1", storage_uri=str(storage),
            change_note="test",
        ))
        session.commit()


def wait_done(job_id: str, timeout: float = 60.0) -> None:
    runner = runner_module._runner
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        runner.poll()
        with runner.session_factory() as session:
            if session.get(RegJob, job_id).status not in ("QUEUED", "RUNNING"):
                return
        time.sleep(0.1)
    raise AssertionError(f"{job_id} did not finish")


@pytest.fixture
def client(api, tmp_path):
    test_client, factory = api
    runner_module._runner.handlers["train"] = FAKE_HANDLER
    add_dataset(factory, "ds-v1", write_dataset(tmp_path / "ds-v1"))
    add_dataset(factory, "ds-v2", write_dataset(tmp_path / "ds-v2"), with_test=False)
    return test_client, factory


# ---- 7.4.10 · 7.4.11 ------------------------------------------------------------------


def test_default_config_then_update_keeps_history(client):
    test_client, factory = client
    r = test_client.get("/api/v1/train-configs/default", headers=KEY)
    assert r.status_code == 200
    assert r.json()["data"] == {"config": DEFAULT_CONFIG, "updated_at": None}

    r = test_client.put("/api/v1/train-configs/default", headers=KEY,
                        json={"config": {"learning_rate": 3e-5, "hard_negatives": 3}})
    assert r.status_code == 200
    saved = r.json()["data"]
    assert saved["config"] == dict(DEFAULT_CONFIG, learning_rate=3e-5, hard_negatives=3)
    assert saved["updated_at"] is not None

    test_client.put("/api/v1/train-configs/default", headers=KEY, json={"config": {"epochs": 2}})
    data = test_client.get("/api/v1/train-configs/default", headers=KEY).json()["data"]
    assert data["config"]["epochs"] == 2 and data["config"]["learning_rate"] == 3e-5
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(RegTrainConfig)) == 2
        assert session.scalar(select(func.count()).select_from(RegTrainConfig).where(
            RegTrainConfig.is_default.is_(True))) == 1


@pytest.mark.parametrize("config", [{"learning_rate": 1e-3}, {"epochs": 11}, {"batch_size": 12},
                                    {"hard_negatives": 0}, {"unknown": 1}])
def test_update_config_out_of_range_is_603(client, config):
    r = client[0].put("/api/v1/train-configs/default", headers=KEY, json={"config": config})
    assert r.status_code == 400
    assert r.json()["result_code"] == 603
    assert next(iter(config)) in r.json()["result_msg"]


def test_update_config_wrong_body_is_603(client):
    r = client[0].put("/api/v1/train-configs/default", headers=KEY, json={"epochs": 2})
    assert r.json()["result_code"] == 603


# ---- 7.4.7 오류 ----------------------------------------------------------------------


@pytest.mark.parametrize(("body", "code"), [
    ({"dataset_version": "ds-v9", "auto_pipeline": False}, 613),
    ({"dataset_version": "ds-v1", "auto_pipeline": False, "config_override": {"epochs": 0}}, 603),
    ({"dataset_version": "ds-v1", "auto_pipeline": False, "init_from": "/etc"}, 603),
    ({"dataset_version": "ds-v2", "auto_pipeline": True}, 603),  # 시험셋 없는 데이터셋
    ({"dataset_version": "ds-v1"}, 600),  # auto_pipeline 기본 true: 6단계 전까지 미구현
])
def test_create_train_job_errors(client, body, code):
    r = client[0].post("/api/v1/train-jobs", headers=KEY, json=body)
    assert r.json()["result_code"] == code


def test_archived_dataset_is_rejected(client, tmp_path):
    add_dataset(client[1], "ds-v3", write_dataset(tmp_path / "ds-v3"), status="ARCHIVED")
    r = client[0].post("/api/v1/train-jobs", headers=KEY, json={"dataset_version": "ds-v3", "auto_pipeline": False})
    assert r.json()["result_code"] == 603


# ---- 7.4.7 · 7.4.8 · 7.4.9 실행 ------------------------------------------------------


def test_train_job_runs_and_reports_curve(client):
    test_client, _ = client
    body = {"dataset_version": "ds-v2", "auto_pipeline": False, "request_id": "run-1",
            "config_override": {"epochs": 2, "seeds": [42]}}
    r = test_client.post("/api/v1/train-jobs", headers=KEY, json=body)
    assert r.status_code == 202
    job_id = r.json()["data"]["job_id"]
    assert job_id == "train-0001"

    again = test_client.post("/api/v1/train-jobs", headers=KEY, json=body)
    assert again.json()["data"]["job_id"] == job_id

    wait_done(job_id)
    data = test_client.get(f"/api/v1/train-jobs/{job_id}", headers=KEY).json()["data"]
    assert data["status"] == "SUCCEEDED", data
    assert data["stage"] == "train" and data["progress"] == 1.0
    assert [p["epoch"] for p in data["curve"]] == [1, 2]
    assert data["best_epoch"] == 2
    checkpoint = Path(data["checkpoint_uri"])
    assert checkpoint.name == "checkpoint" and (checkpoint / "train_meta.json").exists()
    assert checkpoint.parent == get_settings().data_root / "checkpoints" / job_id
    assert data["config"]["seed"] == 42 and data["config"]["pos_weight"] == pytest.approx(4 / 3, abs=1e-4)
    assert data["error_code"] is None

    r = test_client.delete(f"/api/v1/train-jobs/{job_id}", headers=KEY)
    assert r.json()["result_code"] == 608


def test_get_unknown_or_non_train_job_is_613(client):
    test_client, factory = client
    with factory() as session:
        session.add(RegJob(job_id="eval-0001", type="eval", status="SUCCEEDED"))
        session.commit()
    for job_id in ("train-0099", "eval-0001"):
        assert test_client.get(f"/api/v1/train-jobs/{job_id}", headers=KEY).json()["result_code"] == 613
        assert test_client.delete(f"/api/v1/train-jobs/{job_id}", headers=KEY).json()["result_code"] == 613
