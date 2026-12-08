"""fp16 변환 작업 핸들러 (7.4.15). 작업 실행기가 별도 프로세스에서 부른다: modules.export.job:run_export_job

payload(학습서버 API가 만든다): train_job_id, checkpoint_dir, exports_root, repeats, backend(시험용 "모듈:이름")
변환본은 {exports_root}/{export_job_id}/ 에 둔다. 자동 연결 학습(7.4.7)도 export_model을 같은 입력으로 부른다.
결과(7.4.25 result): model_uri · latency_p95_ms · artifact_sha256 · checkpoint_uri
"""

import importlib
import json
from pathlib import Path
from typing import Optional

from modules.export import (
    EXPORT_META,
    LATENCY_PAIRS,
    LATENCY_REPEATS,
    WEIGHTS_FILE,
    export_fp16,
    measure_latency,
    sha256_file,
)


def _load_backend(path: Optional[str]):
    if not path:
        return None
    module_name, _, attr = path.partition(":")
    return getattr(importlib.import_module(module_name), attr)()


def export_model(ctx, payload: dict, export_job_id: str) -> dict:
    backend = _load_backend(payload.get("backend"))
    output_dir = Path(payload["exports_root"]) / export_job_id
    ctx.report(stage="export", progress=0.05)
    export_fp16(payload["checkpoint_dir"], output_dir, backend=backend)
    ctx.report(progress=0.5)
    ctx.check_cancel()
    latency = measure_latency(str(output_dir), LATENCY_PAIRS, int(payload.get("repeats", LATENCY_REPEATS)),
                              backend=backend)
    result = {
        "model_uri": str(output_dir),
        "latency_p95_ms": latency,
        "artifact_sha256": sha256_file(output_dir / WEIGHTS_FILE),
        "checkpoint_uri": payload["checkpoint_dir"],
        "train_job_id": payload["train_job_id"],
        "precision": "fp16",
    }
    (output_dir / EXPORT_META).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def run_export_job(ctx) -> dict:
    return export_model(ctx, ctx.payload, ctx.job_id)
