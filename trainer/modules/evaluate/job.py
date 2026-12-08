"""평가 작업 핸들러 (7.4.12). 작업 실행기가 별도 프로세스에서 부른다: modules.evaluate.job:run_eval_job

payload(학습서버 API가 만든다): fp16_dir, fp32_dir, dataset_dir, max_fpr, latency_p95_ms, evaluations_root,
dataset_version, validation_set_version, test_set_version, baselines, factory(시험용 "모듈:이름")
  baselines(시험셋이 있고 with_baselines일 때만): pretrained_dir(②를 새로 잴 때) · base_model ·
  baseline_scores_path(①③ 로컬 점수 파일, design-changes 18번) · reused(API가 찾은 재사용 결과)
결과는 result["evaluation"]에 남기고, API 프로세스가 작업이 끝난 뒤 reg_evaluations로 옮긴다(app.jobs.finalize).
평가 리포트 파일({DATA_ROOT}/evaluations/eval-NNNN.json, 7.4.29)에는 7.4.13 응답 칸과
질문별 최고 점수를 남긴다. 질문 · 근거 원문은 넣지 않는다(번호 · 라벨 · 점수만).
"""

import importlib
import json
from pathlib import Path
from typing import Optional

from app.jobs.worker import write_json_atomic
from modules.evaluate import BaselineRequest, evaluate

VERSION_FIELDS = ("dataset_version", "validation_set_version", "test_set_version", "export_job_id")


def _load_factory(path: Optional[str]):
    if not path:
        return None
    module_name, _, attr = path.partition(":")
    return getattr(importlib.import_module(module_name), attr)()


def _baseline_request(payload: dict) -> Optional[BaselineRequest]:
    spec = payload.get("baselines")
    if not spec:
        return None
    score_path = spec.get("baseline_scores_path")
    return BaselineRequest(
        pretrained_dir=Path(spec["pretrained_dir"]) if spec.get("pretrained_dir") else None,
        base_model=spec.get("base_model") or "",
        score_file=json.loads(Path(score_path).read_text(encoding="utf-8")) if score_path else None,
        validation_set_version=payload.get("validation_set_version"),
        test_set_version=payload.get("test_set_version"),
    )


def run_eval_job(ctx) -> dict:
    return evaluate_model(ctx, ctx.payload, ctx.payload["job_id"])


def evaluate_model(ctx, payload: dict, evaluation_id: str) -> dict:
    """평가하고 {"evaluation": 리포트}를 돌려준다. 자동 연결 학습(7.4.7)도 같은 입력으로 부른다."""
    from modules.evaluate.baselines import EVALUATORS, llm_only_from

    ctx.report(stage="eval", progress=0.0)
    request = _baseline_request(payload)
    result = evaluate(
        Path(payload["fp16_dir"]),
        Path(payload["fp32_dir"]),
        Path(payload["dataset_dir"]),
        float(payload.get("max_fpr", 0.04)),
        factory=_load_factory(payload.get("factory")),
        report=ctx.report,
        check_cancel=ctx.check_cancel,
        baselines=request,
    )
    report = result.report
    report["latency_p95_ms"] = payload.get("latency_p95_ms")
    if request is not None:
        merged = list(report.get("baselines") or []) + list(payload["baselines"].get("reused") or [])
        merged.sort(key=lambda entry: EVALUATORS.index(entry["evaluator"]))
        report["baselines"] = merged
        report["llm_only"] = llm_only_from(merged)
    if payload.get("evaluations_root"):
        report_path = Path(payload["evaluations_root"]) / f"{evaluation_id}.json"
        report["report_uri"] = str(report_path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(report_path, {
            "evaluation_id": evaluation_id,
            **{field: payload.get(field) for field in VERSION_FIELDS},
            **report,
            "questions": result.questions,
        })
    # 검증셋 곡선 · 베이스라인 곡선은 리포트 파일에만 둔다(레지스트리 DB에는 시험셋 곡선만)
    report.pop("valid_roc_points", None)
    if report.get("baselines"):
        report["baselines"] = [{k: v for k, v in entry.items() if k != "roc_points"} for entry in report["baselines"]]
    return {"evaluation": report}
