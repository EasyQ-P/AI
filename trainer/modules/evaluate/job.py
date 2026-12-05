"""평가 작업 핸들러 (7.4.12). 작업 실행기가 별도 프로세스에서 부른다: modules.evaluate.job:run_eval_job

payload(학습서버 API가 만든다): fp16_dir, fp32_dir, dataset_dir, max_fpr, latency_p95_ms, evaluations_root,
dataset_version, validation_set_version, test_set_version, factory(시험용 "모듈:이름")
결과는 result["evaluation"]에 남기고, API 프로세스가 작업이 끝난 뒤 reg_evaluations로 옮긴다(app.jobs.finalize).
평가 리포트 파일({DATA_ROOT}/evaluations/eval-NNNN.json, 7.4.29)에는 7.4.13 응답 칸과
질문별 최고 점수를 남긴다. 질문 · 근거 원문은 넣지 않는다(번호 · 라벨 · 점수만).
"""

import importlib
from pathlib import Path
from typing import Optional

from app.jobs.worker import write_json_atomic
from modules.evaluate import evaluate

VERSION_FIELDS = ("dataset_version", "validation_set_version", "test_set_version", "export_job_id")


def _load_factory(path: Optional[str]):
    if not path:
        return None
    module_name, _, attr = path.partition(":")
    return getattr(importlib.import_module(module_name), attr)()


def run_eval_job(ctx) -> dict:
    payload = ctx.payload
    ctx.report(stage="eval", progress=0.0)
    result = evaluate(
        Path(payload["fp16_dir"]),
        Path(payload["fp32_dir"]),
        Path(payload["dataset_dir"]),
        float(payload.get("max_fpr", 0.04)),
        factory=_load_factory(payload.get("factory")),
        report=ctx.report,
        check_cancel=ctx.check_cancel,
    )
    report = result.report
    report["latency_p95_ms"] = payload.get("latency_p95_ms")
    if payload.get("evaluations_root"):
        report_path = Path(payload["evaluations_root"]) / f"{payload['job_id']}.json"
        report["report_uri"] = str(report_path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(report_path, {
            "evaluation_id": payload.get("job_id"),
            **{field: payload.get(field) for field in VERSION_FIELDS},
            **report,
            "questions": result.questions,
        })
    return {"evaluation": report}
