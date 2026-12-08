"""자동 연결 학습(7.4.7 auto_pipeline, 6.4.5). 학습 작업 프로세스 하나가 GPU 단계를 이어서 한다.

학습 → fp16 변환(7.4.15와 같은 함수) → 평가(7.4.12와 같은 함수) → stage = register로 끝낸다.
등록 조건 확인 · 등록 · 비교는 레지스트리 DB가 필요해 API 프로세스가 작업이 끝난 뒤 한다(app.jobs.finalize).
fp16 하락이 0.01을 넘으면 HELD(precision_drop)로 멈춘다(이후 단계 없음).

payload["pipeline"](API가 만든다): export_job_id · evaluation_id(제출 때 미리 정한 번호), export(변환 입력),
eval(평가 입력: 데이터셋 · 검증 · 시험셋 버전 · 베이스라인), memo
단계마다 결과를 result에 쌓아 두어, 중간에 실패 · 중단돼도 끝난 단계는 API가 기록한다.
"""

from typing import Any

from app.jobs.worker import JobHeld
from modules.evaluate.criteria import MAX_PRECISION_DROP, value

# 전체 진행률에서 단계별 구간(학습이 대부분을 차지한다)
TRAIN_END, EXPORT_END, EVAL_END = 0.6, 0.7, 0.98
PIPELINE_KEYS = ("export_job_id", "evaluation_id", "memo")


class StageContext:
    """단계 핸들러에 넘기는 ctx. 단계 안의 진행률(0~1)을 전체 구간으로 바꿔 남긴다."""

    def __init__(self, ctx, start: float, end: float):
        self._ctx = ctx
        self._start = start
        self._end = end
        self.job_id = ctx.job_id
        self.payload = ctx.payload

    def check_cancel(self) -> None:
        self._ctx.check_cancel()

    def report(self, **fields: Any) -> None:
        if isinstance(fields.get("progress"), (int, float)):
            fields["progress"] = self._start + (self._end - self._start) * min(max(fields["progress"], 0.0), 1.0)
        self._ctx.report(**fields)


def run_pipeline(ctx) -> dict:
    from modules.evaluate.job import evaluate_model
    from modules.export.job import export_model
    from modules.train.job import train_stage

    spec = ctx.payload["pipeline"]
    result: dict = {"pipeline": {key: spec.get(key) for key in PIPELINE_KEYS}}
    result["pipeline"].update({key: spec["eval"].get(key) for key in (
        "dataset_version", "validation_set_version", "test_set_version", "retrieval_config_version")})

    trained = train_stage(StageContext(ctx, 0.0, TRAIN_END))
    checkpoint = trained["checkpoint_uri"]
    result["train"] = trained["train"]
    ctx.report(result=result)
    ctx.check_cancel()

    export_job_id = spec["export_job_id"]
    ctx.report(stage="export", export_job_id=export_job_id)
    export = export_model(StageContext(ctx, TRAIN_END, EXPORT_END),
                          dict(spec["export"], train_job_id=ctx.job_id, checkpoint_dir=checkpoint), export_job_id)
    result["export"] = export
    ctx.report(result=result)
    ctx.check_cancel()

    evaluation_id = spec["evaluation_id"]
    ctx.report(stage="eval", evaluation_id=evaluation_id)
    eval_payload = dict(spec["eval"], export_job_id=export_job_id, fp16_dir=export["model_uri"],
                        fp32_dir=checkpoint, latency_p95_ms=export.get("latency_p95_ms"))
    result["evaluation"] = evaluate_model(StageContext(ctx, EXPORT_END, EVAL_END), eval_payload,
                                          evaluation_id)["evaluation"]
    ctx.report(result=result)

    drop = value(result["evaluation"].get("precision_auc_drop"))
    if drop is not None and drop > MAX_PRECISION_DROP:
        raise JobHeld("precision_drop")
    ctx.check_cancel()  # 중단 신호가 왔으면 등록(시험셋 사용 횟수 포함)으로 넘어가지 않는다(7.4.9)
    ctx.report(stage="register", progress=EVAL_END)
    return result
