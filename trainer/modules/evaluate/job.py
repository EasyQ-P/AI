"""평가 작업 핸들러 (7.4.12). 작업 실행기가 별도 프로세스에서 부른다: modules.evaluate.job:run_eval_job

payload(학습서버 API가 만든다): fp16_dir, fp32_dir, dataset_dir, max_fpr, latency_p95_ms, factory(시험용 "모듈:이름")
결과는 result["evaluation"]에 남기고, API 프로세스가 작업이 끝난 뒤 reg_evaluations로 옮긴다(app.jobs.finalize).
지금은 검증셋 부분만 잰다(design-changes 15번).
"""

import importlib
from pathlib import Path
from typing import Optional

from modules.evaluate import evaluate_validation


def _load_factory(path: Optional[str]):
    if not path:
        return None
    module_name, _, attr = path.partition(":")
    return getattr(importlib.import_module(module_name), attr)()


def run_eval_job(ctx) -> dict:
    payload = ctx.payload
    ctx.report(stage="eval", progress=0.0)
    report = evaluate_validation(
        Path(payload["fp16_dir"]),
        Path(payload["fp32_dir"]),
        Path(payload["dataset_dir"]),
        float(payload.get("max_fpr", 0.04)),
        factory=_load_factory(payload.get("factory")),
        report=ctx.report,
        check_cancel=ctx.check_cancel,
    )
    report["latency_p95_ms"] = payload.get("latency_p95_ms")
    return {"evaluation": report}
