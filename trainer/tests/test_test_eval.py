"""시험셋 평가(6.4.8 3, 9.2): 오차 범위 · 라벨별 이관율 · 출처별 · 쌍 단위 · 서비스 지표, 리포트 파일 · 실행 로그."""

import json
from pathlib import Path

import pytest
from eval_fakes import FakeScorerFactory
from test_export_eval import KEY, train_once, wait_done
from test_export_eval import client as client  # noqa: F401  (픽스처 재사용)
from train_fakes import write_dataset

from app.db.models import RegDataset, RegEvaluation, RegTestSet
from modules.evaluate import evaluate, sigmoid
from modules.evaluate.stats import auc_with_ci, wilson

TAU = sigmoid(2.0)


def test_wilson_interval():
    assert wilson(0, 0) == {"value": None, "ci_low": None, "ci_high": None}
    w = wilson(20, 400)  # 5% · n 400 → 설계서 근사 ±2.1%p 근처
    assert w["value"] == 0.05 and 0.03 < w["ci_low"] < 0.05 < w["ci_high"] < 0.08
    assert wilson(0, 50)["ci_low"] == 0.0 and wilson(50, 50)["ci_high"] == 1.0


def test_auc_ci_is_stable_and_contains_value():
    labels = [1] * 30 + [0] * 70
    scores = [0.5 + (i % 7) / 10 for i in range(30)] + [0.2 + (i % 9) / 10 for i in range(70)]
    first = auc_with_ci(labels, scores, rounds=200)
    assert first == auc_with_ci(labels, scores, rounds=200)  # 고정 시드
    assert first["ci_low"] <= first["value"] <= first["ci_high"]
    assert auc_with_ci([1, 1], [0.1, 0.2])["value"] is None


def test_evaluate_with_test_set(tmp_path):
    result = evaluate(tmp_path, tmp_path, write_dataset(tmp_path / "ds", with_test=True), factory=FakeScorerFactory())
    r = result.report
    assert r["threshold"] == pytest.approx(TAU)  # 검증셋에서 정한 τ 그대로
    # 질문 평가 대상: 답변 가능 t1 · t2, 이관 대상 t5 · t6 · t7. t6(의견)만 [pos]와 동점 → AUC (2.5 + 2.5) / 6
    assert r["roc_auc"]["value"] == pytest.approx(5 / 6, abs=1e-6)
    assert r["false_answer_rate"]["value"] == pytest.approx(1 / 3, abs=1e-6)
    assert r["tpr"]["value"] == 1.0
    assert r["eval_counts"] == {"answerable_in_candidates": 2, "escalation_targets": 3}
    assert r["valid_eval_counts"] == {"answerable_in_candidates": 2, "escalation_targets": 2}
    assert r["escalation_by_label"] == {"ANSWERABLE": 0.0, "INSUFFICIENT_EVIDENCE": 1.0, "OPINION": 0.0}
    assert r["by_question_source"]["HUMAN"]["roc_auc"] == 1.0
    assert r["by_question_source"]["STUDENT"]["roc_auc"] == 0.75
    # 쌍: 정답 t1-c1(높음) · t2-c2(낮음), 오답 중 높음 2 · 낮음 11 → (12 + 5.5) / 26
    assert r["pair_roc_auc"] == pytest.approx(17.5 / 26, abs=1e-6)
    assert r["service_metrics"]["retrieval_success_rate"] == 0.5        # t1 · t2 / t1~t4
    assert r["service_metrics"]["retrieval_fail_answer_rate"] == 0.5    # t3만 답한다
    assert r["service_metrics"]["evidence_hit_rate"] == 0.5             # t1 적중, t2 빗나감
    assert r["roc_points"][-1] == {"fpr": 1.0, "tpr": 1.0, "threshold": pytest.approx(sigmoid(-2.0))}
    tests = {q["eval_question_id"]: q for q in result.questions["test"]}
    assert set(tests) == {f"t{i}" for i in range(1, 8)}
    assert tests["t2"]["top_evidence_id"] == "t2-c1" and tests["t4"]["in_question_eval"] is False
    assert all("question_text" not in q and "tq" not in json.dumps(q) for q in tests.values())  # 원문 없음


def test_duplicate_question_ids_fail(tmp_path):
    dataset = write_dataset(tmp_path / "ds", with_test=True)
    lines = (dataset / "test.jsonl").read_text(encoding="utf-8").splitlines()
    (dataset / "test.jsonl").write_text("\n".join(lines + lines[:1]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        evaluate(tmp_path, tmp_path, dataset, factory=FakeScorerFactory())


def test_evaluate_without_test_set_keeps_validation_only(tmp_path):
    r = evaluate(tmp_path, tmp_path, write_dataset(tmp_path / "ds"), factory=FakeScorerFactory()).report
    assert "roc_auc" not in r and "service_metrics" not in r
    assert r["eval_counts"] == r["valid_eval_counts"] and r["roc_points"] == r["valid_roc_points"]


def test_api_evaluation_with_test_set_writes_report_and_log(client, tmp_path, monkeypatch):  # noqa: F811
    from app.core.config import get_settings

    # DATA_ROOT는 시험 전체가 같이 쓴다 → 다른 시험의 exports/export-0001과 겹치지 않게 이 시험만 따로 둔다
    monkeypatch.setattr(get_settings(), "data_root", tmp_path / "data")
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
    train_id = train_once(test_client)
    checkpoint = Path(test_client.get(f"/api/v1/train-jobs/{train_id}", headers=KEY).json()["data"]["checkpoint_uri"])
    (checkpoint / "model.safetensors").write_bytes(b"fp32-weights")
    export_id = test_client.post("/api/v1/export-jobs", headers=KEY,
                                 json={"train_job_id": train_id}).json()["data"]["job_id"]
    assert wait_done(export_id).status == "SUCCEEDED"

    r = test_client.post("/api/v1/evaluations", headers=KEY,
                         json={"target": {"export_job_id": export_id}, "dataset_version": "ds-v2",
                               "with_baselines": False})
    evaluation_id = r.json()["data"]["evaluation_id"]
    assert wait_done(evaluation_id).status == "SUCCEEDED"
    data = test_client.get(f"/api/v1/evaluations/{evaluation_id}", headers=KEY).json()["data"]
    assert data["test_set_version"] == "test-v1"
    assert data["roc_auc"]["value"] == pytest.approx(5 / 6, abs=1e-6)
    assert data["service_metrics"]["evidence_hit_rate"] == 0.5
    assert data["escalation_by_label"]["OPINION"] == 0.0

    data_root = get_settings().data_root
    report_file = data_root / "evaluations" / f"{evaluation_id}.json"
    saved = json.loads(report_file.read_text(encoding="utf-8"))
    assert saved["evaluation_id"] == evaluation_id and saved["test_set_version"] == "test-v1"
    assert len(saved["questions"]["test"]) == 7 and "valid_roc_points" in saved
    with factory() as session:
        evaluation = session.get(RegEvaluation, evaluation_id)
        assert evaluation.test_set_version == "test-v1"
        assert "valid_roc_points" not in evaluation.metrics
        assert evaluation.metrics["report_uri"] == str(report_file)

    log_lines = [json.loads(line) for f in (tmp_path / "logs").glob("trainer-*.jsonl")
                 for line in f.read_text(encoding="utf-8").splitlines()]
    events = [(x["event"], x["job_ref"]) for x in log_lines]
    assert ("job.submitted", evaluation_id) in events and ("job.finished", evaluation_id) in events
    assert all(x["service"] == "training" and x["code"] for x in log_lines)
