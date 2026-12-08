"""베이스라인 3종(6.4.8 5): ②는 학과 서버에서 채점, ①③은 로컬 점수 파일(design-changes 18번), 재사용 · τ_LLM."""

import json
import math
from pathlib import Path

import pytest
from eval_fakes import FakeScorerFactory
from test_export_eval import KEY, wait_done
from test_export_eval import client as client  # noqa: F401  (픽스처 재사용)
from train_fakes import write_dataset

from app.db.models import RegDataset, RegEvaluation, RegTestSet
from modules.evaluate import TEST_FILE, VALIDATION_FILE, BaselineRequest, evaluate, load_rows
from modules.evaluate.baselines import LLM_ALL_ESCALATE, SCORES_FORMAT


def score_file(dataset_dir: Path, sonnet_null: tuple = ("t5",), sonnet_flat: bool = False) -> dict:
    """[pos] 후보가 있으면 높은 점수. ①은 후보별, ③은 질문별 정수(sonnet_null은 해석 실패)."""
    data = {"format": SCORES_FORMAT, "validation_set_version": "val-v1", "test_set_version": "test-v1",
            "SIMILARITY": {"config": {"embedding_model": "fake-embed", "dimensions": 8}},
            "SONNET_ONLY": {"config": {"llm_model_id": "claude-sonnet-5-5", "llm_prompt_version": "llm-only-v1"}}}
    for split, name in (("validation", VALIDATION_FILE), ("test", TEST_FILE)):
        rows = load_rows(dataset_dir / name)
        data["SIMILARITY"][split] = {
            r.question_id: {cid: (0.9 if "[pos]" in text else 0.1) for cid, text in zip(r.candidate_ids, r.evidences)}
            for r in rows}
        data["SONNET_ONLY"][split] = {
            r.question_id: None if r.question_id in sonnet_null else
            (50 if sonnet_flat else (80 if any("[pos]" in t for t in r.evidences) else 10))
            for r in rows}
    return data


def request(tmp_path: Path, data: dict, pretrained: bool = True) -> BaselineRequest:
    pretrained_dir = tmp_path / "pretrained"
    pretrained_dir.mkdir(exist_ok=True)
    return BaselineRequest(pretrained_dir=pretrained_dir if pretrained else None, base_model="base",
                           score_file=data, validation_set_version="val-v1", test_set_version="test-v1")


def test_three_baselines(tmp_path):
    dataset = write_dataset(tmp_path / "ds", with_test=True)
    report = evaluate(tmp_path, tmp_path, dataset, factory=FakeScorerFactory(),
                      baselines=request(tmp_path, score_file(dataset))).report
    by = {b["evaluator"]: b for b in report["baselines"]}
    assert list(by) == ["SIMILARITY", "PRETRAINED", "SONNET_ONLY"]
    sim, pre, llm = by["SIMILARITY"], by["PRETRAINED"], by["SONNET_ONLY"]
    assert sim["threshold"] == 0.9 and sim["roc_auc"] == pytest.approx(5 / 6, abs=1e-6)
    assert sim["false_answer_rate"] == pytest.approx(1 / 3, abs=1e-6) and sim["tpr"] == 1.0
    assert sim["pair_roc_auc"] == pytest.approx(17.5 / 26, abs=1e-6)
    # ② 모두 같은 점수 → FPR 4%를 만족하는 점수가 없어 모두 이관
    assert pre["roc_auc"] == 0.5 and pre["tpr"] == 0.0 and pre["threshold"] == math.nextafter(0.5, math.inf)
    assert pre["config"] == {"base_model": "base"}
    assert llm["threshold"] == 80 and llm["roc_auc"] == pytest.approx(5 / 6, abs=1e-6)
    assert llm["unparsed"] == {"validation": 0, "test": 1} and "pair_roc_auc" not in llm
    assert all(b["reused"] is False and b["max_fpr"] == 0.04 for b in report["baselines"])


def test_tau_llm_is_101_when_no_score_qualifies(tmp_path):
    dataset = write_dataset(tmp_path / "ds", with_test=True)
    data = score_file(dataset, sonnet_null=(), sonnet_flat=True)
    report = evaluate(tmp_path, tmp_path, dataset, factory=FakeScorerFactory(),
                      baselines=request(tmp_path, data, pretrained=False)).report
    llm = {b["evaluator"]: b for b in report["baselines"]}["SONNET_ONLY"]
    assert llm["threshold"] == LLM_ALL_ESCALATE and llm["tpr"] == 0.0 and llm["false_answer_rate"] == 0.0


@pytest.mark.parametrize("breaker", [
    lambda d: d.update(format="other"),
    lambda d: d.update(test_set_version="test-v9"),
    lambda d: d["SONNET_ONLY"]["test"].pop("t1"),
    lambda d: d["SONNET_ONLY"]["test"].update(t1=101),
    lambda d: d["SIMILARITY"]["validation"]["row-1"].pop("0"),
    lambda d: d["SONNET_ONLY"]["config"].pop("llm_prompt_version"),
])
def test_bad_score_file_fails_before_scoring(tmp_path, breaker):
    dataset = write_dataset(tmp_path / "ds", with_test=True)
    data = score_file(dataset)
    breaker(data)
    factory = FakeScorerFactory()
    with pytest.raises(ValueError):
        evaluate(tmp_path, tmp_path, dataset, factory=factory, baselines=request(tmp_path, data))
    assert factory.opened == []  # GPU를 쓰기 전에 멈춘다


def test_api_baselines_then_reuse(client, tmp_path, monkeypatch):  # noqa: F811
    from app.core.config import get_settings

    data_root = tmp_path / "data"
    monkeypatch.setattr(get_settings(), "data_root", data_root)
    test_client, factory = client
    dataset_dir = write_dataset(tmp_path / "ds-v2", with_test=True)
    with factory() as session:
        session.add(RegTestSet(test_set_version="test-v1"))
        session.flush()
        session.add(RegDataset(
            dataset_version="ds-v2", status="READY", contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version="test-v1", eval_slide_version="es-v1", storage_uri=str(dataset_dir), change_note="t",
        ))
        session.commit()
    pretrained = tmp_path / "pretrained"
    pretrained.mkdir()
    r = test_client.post("/api/v1/train-jobs", headers=KEY, json={
        "dataset_version": "ds-v2", "auto_pipeline": False,
        "config_override": {"epochs": 2, "seeds": [42], "base_model": str(pretrained)}})
    train_id = r.json()["data"]["job_id"]
    assert wait_done(train_id).status == "SUCCEEDED"
    checkpoint = Path(test_client.get(f"/api/v1/train-jobs/{train_id}", headers=KEY).json()["data"]["checkpoint_uri"])
    (checkpoint / "model.safetensors").write_bytes(b"fp32-weights")
    export_id = test_client.post("/api/v1/export-jobs", headers=KEY,
                                 json={"train_job_id": train_id}).json()["data"]["job_id"]
    assert wait_done(export_id).status == "SUCCEEDED"

    outside = tmp_path / "scores.json"
    outside.write_text(json.dumps(score_file(dataset_dir)), encoding="utf-8")
    body = {"target": {"export_job_id": export_id}, "dataset_version": "ds-v2"}
    r = test_client.post("/api/v1/evaluations", headers=KEY, json={**body, "baseline_scores_path": str(outside)})
    assert r.json()["result_code"] == 603  # upload 밖

    upload = data_root / "upload" / "baselines.json"
    upload.parent.mkdir(parents=True)
    upload.write_text(json.dumps(score_file(dataset_dir)), encoding="utf-8")
    first = test_client.post("/api/v1/evaluations", headers=KEY,
                             json={**body, "baseline_scores_path": str(upload)}).json()["data"]["evaluation_id"]
    assert wait_done(first).status == "SUCCEEDED"
    data = test_client.get(f"/api/v1/evaluations/{first}", headers=KEY).json()["data"]
    assert [b["evaluator"] for b in data["baselines"]] == ["SIMILARITY", "PRETRAINED", "SONNET_ONLY"]
    assert not any(b["reused"] for b in data["baselines"])
    assert data["llm_only"] == {"threshold": 80, "llm_model_id": "claude-sonnet-5-5",
                                "llm_prompt_version": "llm-only-v1"}
    saved = json.loads((data_root / "evaluations" / f"{first}.json").read_text(encoding="utf-8"))
    assert all("roc_points" in b for b in saved["baselines"])  # 베이스라인 곡선은 리포트 파일에
    assert all("roc_points" not in b for b in data["baselines"])

    second = test_client.post("/api/v1/evaluations", headers=KEY, json=body).json()["data"]["evaluation_id"]
    assert wait_done(second).status == "SUCCEEDED"
    data2 = test_client.get(f"/api/v1/evaluations/{second}", headers=KEY).json()["data"]
    assert all(b["reused"] and b["reused_from"] == first for b in data2["baselines"])
    assert data2["llm_only"] == data["llm_only"]
    payload = json.loads((tmp_path / "jobs" / second / "payload.json").read_text(encoding="utf-8"))
    assert payload["baselines"]["pretrained_dir"] is None  # ②도 재사용 → GPU로 다시 재지 않는다

    third = test_client.post("/api/v1/evaluations", headers=KEY,
                             json={**body, "max_fpr": 0.05}).json()["data"]["evaluation_id"]
    assert wait_done(third).status == "SUCCEEDED"
    data3 = test_client.get(f"/api/v1/evaluations/{third}", headers=KEY).json()["data"]
    # τ 규칙이 다르면 재사용하지 않는다: ②만 새로 재고 ①③은 점수 파일이 없어 빠진다
    assert [b["evaluator"] for b in data3["baselines"]] == ["PRETRAINED"] and data3["llm_only"] is None
    fourth = test_client.post("/api/v1/evaluations", headers=KEY,
                              json={**body, "llm_prompt_version": "llm-only-v2"}).json()["data"]["evaluation_id"]
    assert wait_done(fourth).status == "SUCCEEDED"
    data4 = test_client.get(f"/api/v1/evaluations/{fourth}", headers=KEY).json()["data"]
    # 프롬프트 버전이 다르면 ③은 재사용하지 않는다(①②는 재사용)
    assert [b["evaluator"] for b in data4["baselines"]] == ["SIMILARITY", "PRETRAINED"]
    with factory() as session:
        assert session.get(RegEvaluation, first).baselines[0]["evaluator"] == "SIMILARITY"
