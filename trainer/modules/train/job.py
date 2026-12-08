"""학습 작업 핸들러 (7.4.7 · 7.4.8). 작업 실행기가 별도 프로세스에서 부른다: modules.train.job:run_train_job

payload(학습서버 API가 만든다): dataset_version, dataset_dir, checkpoints_root, config(실제로 쓸 전체 값), init_from,
auto_pipeline, pipeline(auto_pipeline일 때 변환 · 평가 입력, modules.train.pipeline),
backend(시험용 "모듈:이름", 없으면 torch)
체크포인트는 {checkpoints_root}/{job_id}/checkpoint/ 에 남는다. DB에는 쓰지 않는다(상태 파일만).
"""

import importlib
from pathlib import Path
from typing import Optional

from modules.train.loop import train


def _load_backend(path: Optional[str]):
    if not path:
        return None
    module_name, _, attr = path.partition(":")
    return getattr(importlib.import_module(module_name), attr)()


def train_stage(ctx) -> dict:
    """학습만 한다. 결과 {"train": 요약, "checkpoint_uri": 경로}."""
    payload = ctx.payload
    ctx.report(stage="train", progress=0.0, config=payload["config"])
    info = train(
        payload["config"],
        payload["dataset_version"],
        payload.get("init_from"),
        dataset_dir=Path(payload["dataset_dir"]),
        output_dir=Path(payload["checkpoints_root"]) / ctx.job_id,
        backend=_load_backend(payload.get("backend")),
        report=ctx.report,
        check_cancel=ctx.check_cancel,
    )
    ctx.report(curve=info.curve, best_epoch=info.best_epoch, checkpoint_uri=str(info.path), config=info.config)
    return {"train": info.summary(), "checkpoint_uri": str(info.path)}


def run_train_job(ctx) -> dict:
    if ctx.payload.get("auto_pipeline"):
        from modules.train.pipeline import run_pipeline

        return run_pipeline(ctx)
    return {"train": train_stage(ctx)["train"]}
