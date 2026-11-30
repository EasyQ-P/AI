"""시험 서빙(design-changes 16번): 설정 검증과 기존 판정 API 연결을 확인한다."""

from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from test_inference import KEY, FakeFactory, FakeLock, judgment, wait_for

from app import inference_main
from app.core.config import get_settings
from app.db.models import RegDataset, RegDeployment, RegEvaluation, RegJob, RegModel
from app.serving import InferenceClient, set_inference_client
from modules.inference import JudgeEngine


@pytest.fixture
def served(api, monkeypatch):
    """8000 시험 API를 가짜 채점기를 둔 실제 8001 추론 앱에 연결한다."""
    client, factory = api
    scorer_factory = FakeFactory({"[pos]": 2.0, "[mid]": 0.0})
    engine = JudgeEngine(scorer_factory, FakeLock(), lease_seconds=300)
    monkeypatch.setattr(inference_main, "_engine", engine)
    inner = TestClient(inference_main.app)

    def transport(method, url, body, headers, timeout):
        response = inner.request(method, urlsplit(url).path, content=body, headers=headers)
        return response.status_code, response.content

    set_inference_client(
        InferenceClient("http://127.0.0.1:8001", get_settings().trainer_api_key, transport)
    )
    try:
        yield client, factory, engine
    finally:
        set_inference_client(None)
        engine.shutdown()


def add_evaluation(
    factory,
    *,
    evaluation_status="SUCCEEDED",
    precision_ok=True,
    threshold=0.5,
    model_uri=None,
):
    if model_uri is None:
        model_uri = get_settings().data_root / "exports" / "export-0001"
    Path(model_uri).mkdir(parents=True, exist_ok=True)
    with factory() as session:
        session.add(RegDataset(
            dataset_version="ds-v1",
            status="READY",
            contains_aihub=False,
            statistics={},
            courses_by_split={},
            script_version="s@1",
            retrieval_config_version="rc-v1",
            validation_set_version="val-v1",
            test_set_version=None,
            eval_slide_version="es-v1",
            storage_uri="/datasets/ds-v1",
            change_note="trial serving test",
        ))
        session.flush()
        session.add(RegJob(job_id="eval-0001", type="eval", status=evaluation_status))
        session.add(RegJob(
            job_id="export-0001",
            type="export",
            status="SUCCEEDED",
            result={"model_uri": str(model_uri)},
        ))
        session.add(RegEvaluation(
            evaluation_id="eval-0001",
            target={"export_job_id": "export-0001"},
            dataset_version="ds-v1",
            validation_set_version="val-v1",
            test_set_version=None,
            retrieval_config_version="rc-v1",
            threshold=threshold,
            metrics={"precision_ok": precision_ok},
        ))
        session.commit()
    return Path(model_uri).resolve()


def enable(client):
    return client.put(
        "/api/v1/trial-serving",
        headers=KEY,
        json={"evaluation_id": "eval-0001"},
    )


def test_enable_get_health_keepalive_and_judgment(served):
    client, factory, engine = served
    model_dir = add_evaluation(factory)

    response = enable(client)
    assert response.status_code == 200
    body = response.json()
    assert "team testing" in body["result_msg"]
    assert body["data"] == {
        "enabled": True,
        "export_job_id": "export-0001",
        "evaluation_id": "eval-0001",
        "threshold": 0.5,
        "model_dir": str(model_dir),
        "enabled_at": body["data"]["enabled_at"],
        "overridden_by_deployment": False,
    }
    assert body["data"]["enabled_at"].endswith("+09:00")
    assert client.get("/api/v1/trial-serving", headers=KEY).json()["data"] == body["data"]

    health = client.get("/api/v1/health", headers=KEY).json()["data"]
    assert (health["mode"], health["serving_version"], health["threshold"]) == (
        "CUSTOM", "export-0001", 0.5,
    )

    keepalive = client.post("/api/v1/judge-model/keepalive", headers=KEY)
    assert keepalive.status_code == 200
    wait_for(lambda: engine.status()["loaded"])
    assert client.post("/api/v1/judge-model/keepalive", headers=KEY).json()["data"]["loaded"] is True

    judged = client.post("/api/v1/judgments", headers=KEY, json=judgment())
    assert judged.status_code == 200, judged.json()
    assert judged.json()["data"]["model_version"] == "export-0001"
    assert judged.json()["data"]["decision"] == "ANSWER"


def test_unknown_evaluation_is_613(served):
    client, _, _ = served
    response = client.put(
        "/api/v1/trial-serving", headers=KEY, json={"evaluation_id": "eval-9999"}
    )
    assert response.json()["result_code"] == 613


def test_evaluation_job_must_have_succeeded(served):
    client, factory, _ = served
    add_evaluation(factory, evaluation_status="RUNNING")
    response = enable(client)
    assert response.json()["result_code"] == 610


def test_precision_must_be_acceptable(served):
    client, factory, _ = served
    add_evaluation(factory, precision_ok=False)
    response = enable(client)
    assert response.json()["result_code"] == 610
    assert "precision_ok=true" in response.json()["result_msg"]


def test_export_model_must_be_inside_exports(served, tmp_path):
    client, factory, _ = served
    add_evaluation(factory, model_uri=tmp_path / "outside" / "export-0001")
    response = enable(client)
    assert response.json()["result_code"] == 603


def test_delete_turns_off_trial_serving(served):
    client, factory, _ = served
    add_evaluation(factory)
    assert enable(client).json()["result_code"] == 200

    disabled = client.delete("/api/v1/trial-serving", headers=KEY).json()["data"]
    assert disabled == {
        "enabled": False,
        "export_job_id": None,
        "evaluation_id": None,
        "threshold": None,
        "model_dir": None,
        "enabled_at": None,
        "overridden_by_deployment": False,
    }
    assert client.delete("/api/v1/trial-serving", headers=KEY).json()["data"] == disabled
    health = client.get("/api/v1/health", headers=KEY).json()["data"]
    assert (health["mode"], health["serving_version"], health["threshold"]) == (
        "LLM_ONLY", None, None,
    )
    judged = client.post("/api/v1/judgments", headers=KEY, json=judgment())
    assert (judged.status_code, judged.json()["result_code"]) == (503, 611)


def test_official_deployment_overrides_trial(served):
    client, factory, _ = served
    add_evaluation(factory)
    assert enable(client).json()["result_code"] == 200
    with factory() as session:
        session.add(RegModel(
            model_version="judge-v1",
            dataset_version="ds-v1",
            evaluation_id="eval-0001",
            artifact_uri="/models/judge-v1",
            manifest={},
            threshold=0.7,
            deployable=True,
        ))
        session.flush()
        session.add(RegDeployment(
            mode="CUSTOM",
            serving_version="judge-v1",
            threshold=0.7,
            operation="SWITCH",
        ))
        session.commit()

    health = client.get("/api/v1/health", headers=KEY).json()["data"]
    assert (health["mode"], health["serving_version"], health["threshold"]) == (
        "CUSTOM", "judge-v1", 0.7,
    )
    trial = client.get("/api/v1/trial-serving", headers=KEY).json()["data"]
    assert trial["enabled"] is True
    assert trial["export_job_id"] == "export-0001"
    assert trial["overridden_by_deployment"] is True
