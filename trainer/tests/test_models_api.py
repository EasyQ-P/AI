"""7.4.17~7.4.20 모델 버전 조회 · 메모 · 삭제와 7.4.21 서빙 설정 조회."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.config import get_settings
from app.db.models import (
    RegDataset,
    RegDeployment,
    RegEvaluation,
    RegJob,
    RegModel,
    RegTestSet,
    RegTrialServing,
)

KEY = {"X-API-Key": "test-key"}
BASE = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
CURVE = [{"epoch": 1, "valid_auc": 0.86}, {"epoch": 2, "valid_auc": 0.88}]
ROC = [{"fpr": 0.04, "tpr": 0.61, "threshold": 0.62}]
BASELINES = [{"evaluator": "SIMILARITY", "roc_auc": 0.71}]


def seed(factory, versions=("judge-v1", "judge-v2")) -> dict:
    """데이터셋 하나, 버전마다 학습 → 변환 → 평가 → 모델 행과 DATA_ROOT/models 아래 패키지 폴더."""
    dirs = {}
    with factory() as session:
        session.add(RegTestSet(test_set_version="test-v1", test_use_count=1))
        session.flush()   # 테이블 간 relationship이 없어 부모를 먼저 넣는다
        session.add(RegDataset(
            dataset_version="ds-v1", status="READY", contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version="test-v1", eval_slide_version="es-v1", storage_uri="/datasets/ds-v1", change_note="t",
        ))
        session.flush()
        for i, version in enumerate(versions, start=1):
            package = get_settings().data_root / "models" / version
            package.mkdir(parents=True, exist_ok=True)
            (package / "model.safetensors").write_bytes(b"x")
            dirs[version] = package
            session.add(RegJob(job_id=f"train-{i:04d}", type="train", status="SUCCEEDED", curve=CURVE))
            session.add(RegJob(job_id=f"export-{i:04d}", type="export", status="SUCCEEDED",
                               result={"train_job_id": f"train-{i:04d}", "model_uri": "/x"}))
            session.add(RegEvaluation(
                evaluation_id=f"eval-{i:04d}", target={"export_job_id": f"export-{i:04d}"}, dataset_version="ds-v1",
                validation_set_version="val-v1", test_set_version="test-v1", retrieval_config_version="rc-v1",
                threshold=0.6, metrics={"precision_auc_drop": 0.002, "latency_p95_ms": 180},
                baselines=BASELINES, roc_points=ROC,
            ))
            session.flush()
            session.add(RegModel(
                model_version=version, dataset_version="ds-v1", evaluation_id=f"eval-{i:04d}",
                artifact_uri=str(package),
                manifest={"dataset_version": "ds-v1", "test_set_version": "test-v1", "format": "pytorch-fp16",
                          "threshold": 0.6, "artifact_sha256": "a" * 64,
                          "metrics": {"roc_auc": 0.88, "false_answer_rate": 0.042, "tpr": 0.61}},
                threshold=0.6, deployable=True, compared_with=None, served_before=False,
                memo=None, created_at=BASE + timedelta(minutes=i),
            ))
        session.commit()
    return dirs


def deploy(factory, serving, previous=None, mode="CUSTOM"):
    with factory() as session:
        session.add(RegDeployment(
            mode=mode, serving_version=serving, previous_version=previous, threshold=0.6 if serving else None,
            llm_only_threshold=70, llm_model_id="claude-sonnet-5-5", llm_prompt_version="llm-only-v1",
            operation="SWITCH", deployed_at=BASE,
        ))
        for version in (serving, previous):
            if version:
                session.get(RegModel, version).served_before = True
        session.commit()


def test_list_is_empty_without_models(api):
    client, _ = api
    response = client.get("/api/v1/models", headers=KEY)
    assert response.status_code == 200
    assert response.json()["data"] == {"models": []}


def test_list_newest_first_with_metrics_serving_and_filter(api):
    client, factory = api
    seed(factory)
    deploy(factory, "judge-v1")

    models = client.get("/api/v1/models", headers=KEY).json()["data"]["models"]
    assert [m["model_version"] for m in models] == ["judge-v2", "judge-v1"]
    v1 = models[1]
    assert v1["serving"] is True and v1["served_before"] is True
    assert models[0]["serving"] is False
    # manifest 지표 + 없는 값은 평가에서
    assert v1["roc_auc"] == 0.88 and v1["false_answer_rate"] == 0.042 and v1["tpr"] == 0.61
    assert v1["precision_auc_drop"] == 0.002 and v1["latency_p95_ms"] == 180
    assert v1["test_set_version"] == "test-v1" and v1["dataset_version"] == "ds-v1"
    assert v1["threshold"] == 0.6 and v1["status"] == "REGISTERED"
    assert v1["created_at"].endswith("+09:00")

    with factory() as session:
        session.get(RegModel, "judge-v2").status = "DELETED"
        session.commit()
    registered = client.get("/api/v1/models", params={"status": "REGISTERED"}, headers=KEY).json()["data"]
    assert [m["model_version"] for m in registered["models"]] == ["judge-v1"]
    everything = client.get("/api/v1/models", headers=KEY).json()["data"]["models"]
    assert len(everything) == 2   # status를 안 주면 DELETED도 보인다(서비스 동기화가 DELETED를 반영)

    bad = client.get("/api/v1/models", params={"status": "SERVING"}, headers=KEY)
    assert bad.status_code == 400 and bad.json()["result_code"] == 603


def test_detail_has_manifest_curve_roc_and_baselines(api):
    client, factory = api
    seed(factory)
    data = client.get("/api/v1/models/judge-v2", headers=KEY).json()["data"]
    assert data["manifest"]["model_version"] == "judge-v2"
    assert data["manifest"]["artifact_sha256"] == "a" * 64
    assert data["evaluation_id"] == "eval-0002"
    assert data["train_curve"] == CURVE
    assert data["roc_points"] == ROC
    assert data["baselines"] == BASELINES
    assert data["deployable"] is True and data["compared_with"] is None

    missing = client.get("/api/v1/models/judge-v9", headers=KEY)
    assert missing.status_code == 404 and missing.json()["result_code"] == 613


def test_memo_update(api):
    client, factory = api
    seed(factory)
    response = client.patch("/api/v1/models/judge-v1", json={"memo": "ds-v1 첫 학습"}, headers=KEY)
    assert response.json()["data"] == {"model_version": "judge-v1", "memo": "ds-v1 첫 학습"}
    listed = client.get("/api/v1/models", headers=KEY).json()["data"]["models"]
    assert next(m for m in listed if m["model_version"] == "judge-v1")["memo"] == "ds-v1 첫 학습"

    assert client.patch("/api/v1/models/judge-v9", json={"memo": "x"}, headers=KEY).json()["result_code"] == 613
    too_long = client.patch("/api/v1/models/judge-v1", json={"memo": "x" * 501}, headers=KEY)
    assert too_long.status_code == 400 and too_long.json()["result_code"] == 603


def test_delete_keeps_registry_row_and_removes_package(api):
    client, factory = api
    dirs = seed(factory)
    response = client.delete("/api/v1/models/judge-v2", headers=KEY)
    assert response.status_code == 200
    assert response.json()["data"] == {"model_version": "judge-v2", "status": "DELETED", "package_removed": True}
    assert not dirs["judge-v2"].exists()
    with factory() as session:
        model = session.get(RegModel, "judge-v2")
        assert model.status == "DELETED" and model.manifest["metrics"]["roc_auc"] == 0.88

    again = client.delete("/api/v1/models/judge-v2", headers=KEY)
    assert again.status_code == 200 and again.json()["data"]["status"] == "DELETED"
    assert client.delete("/api/v1/models/judge-v9", headers=KEY).json()["result_code"] == 613


def test_delete_refuses_serving_and_previous_versions(api):
    client, factory = api
    dirs = seed(factory, ("judge-v1", "judge-v2", "judge-v3"))
    deploy(factory, "judge-v2", previous="judge-v1")
    for version in ("judge-v2", "judge-v1"):
        response = client.delete(f"/api/v1/models/{version}", headers=KEY)
        assert response.status_code == 409 and response.json()["result_code"] == 610
        assert dirs[version].exists()
    assert client.delete("/api/v1/models/judge-v3", headers=KEY).json()["data"]["status"] == "DELETED"

    # LLM_ONLY로 롤백한 뒤에도 직전 서빙 버전은 지킨다
    deploy(factory, None, previous="judge-v2", mode="LLM_ONLY")
    assert client.delete("/api/v1/models/judge-v2", headers=KEY).json()["result_code"] == 610
    assert client.delete("/api/v1/models/judge-v1", headers=KEY).json()["data"]["status"] == "DELETED"


def test_delete_never_touches_folders_outside_models_root(api, tmp_path: Path):
    client, factory = api
    seed(factory, ("judge-v1",))
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    with factory() as session:
        session.get(RegModel, "judge-v1").artifact_uri = str(outside)
        session.commit()
    data = client.delete("/api/v1/models/judge-v1", headers=KEY).json()["data"]
    assert data["status"] == "DELETED" and data["package_removed"] is False
    assert outside.exists()


def test_deployment_before_any_deployment_is_llm_only(api):
    client, _ = api
    data = client.get("/api/v1/deployment", headers=KEY).json()["data"]
    assert data == {
        "mode": "LLM_ONLY", "serving_version": None, "previous_version": None, "threshold": None,
        "llm_only_threshold": None, "llm_model_id": None, "llm_prompt_version": None, "deployed_at": None,
    }


def test_deployment_shows_trial_serving_like_health(api):
    client, factory = api
    seed(factory, ("judge-v1",))
    with factory() as session:
        session.add(RegTrialServing(id=1, export_job_id="export-0001", evaluation_id="eval-0001",
                                    model_dir="/exports/export-0001", threshold=0.55, enabled_at=BASE))
        session.commit()
    data = client.get("/api/v1/deployment", headers=KEY).json()["data"]
    assert data["mode"] == "CUSTOM" and data["serving_version"] == "export-0001"
    assert data["threshold"] == 0.55 and data["llm_only_threshold"] is None
    assert data["deployed_at"].endswith("+09:00")


def test_deployment_returns_latest_official_row(api):
    client, factory = api
    seed(factory)
    deploy(factory, "judge-v1")
    deploy(factory, "judge-v2", previous="judge-v1")
    data = client.get("/api/v1/deployment", headers=KEY).json()["data"]
    assert data["mode"] == "CUSTOM"
    assert data["serving_version"] == "judge-v2" and data["previous_version"] == "judge-v1"
    assert data["threshold"] == 0.6 and data["llm_only_threshold"] == 70
    assert data["llm_model_id"] == "claude-sonnet-5-5" and data["llm_prompt_version"] == "llm-only-v1"
    assert data["deployed_at"].endswith("+09:00")
