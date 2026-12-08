"""작업이 끝났을 때 API 프로세스에서 결과를 다른 레지스트리 표로 옮긴다(작업 프로세스는 DB에 쓰지 않는다).

작업 실행기(runner)가 작업 종류별로 부른다. 여러 번 불려도 같은 결과가 되게 쓴다(멱등).
"""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Code, TrainerError
from app.db.models import RegEvaluation, RegFault, RegJob
from modules.fault import record_fault


def finalize_collection(session: Session, job: RegJob) -> None:
    """수집 작업에서 빠진 항목(result["excluded_items"])을 하나씩 장애 602로 남긴다(7.4.6)."""
    recorded = set(session.scalars(select(RegFault.message).where(RegFault.job_id == job.job_id)))
    for item in (job.result or {}).get("excluded_items") or []:
        message = f"source {item['index']} ({item['name']}): {item['reason']}"
        if message not in recorded:
            record_fault(int(Code.COLLECTION_FAILED), "collect", job.job_id, message, session=session)


def apply_evaluation_report(evaluation: RegEvaluation, report: dict) -> None:
    """평가 리포트(작업 결과) → reg_evaluations 칸."""
    report = dict(report)
    evaluation.threshold = report.pop("threshold")
    evaluation.roc_points = report.pop("roc_points")
    evaluation.baselines = report.pop("baselines", None)
    evaluation.llm_only = report.pop("llm_only", None)
    evaluation.metrics = report


def finalize_evaluation(session: Session, job: RegJob) -> None:
    """평가 작업 결과(result["evaluation"]) → reg_evaluations(같은 번호)."""
    evaluation = session.get(RegEvaluation, job.job_id)
    report = (job.result or {}).get("evaluation") or {}
    if evaluation is None or not report:
        raise ValueError(f"evaluation result missing: {job.job_id}")
    apply_evaluation_report(evaluation, report)


# ---- 자동 연결 학습(7.4.7 auto_pipeline) ---------------------------------------------------------


def _stage_job(session: Session, job_id: str, job_type: str, result: Optional[dict], parent: RegJob) -> RegJob:
    """자동 연결 학습이 미리 정한 번호로 변환 · 평가 작업 행을 만든다. 결과가 있으면 SUCCEEDED,
    없으면(그 단계에서 실패 · 중단) 학습 작업과 같은 상태로 남긴다(장애 기록은 학습 작업에 하나)."""
    row = session.get(RegJob, job_id)
    if row is None:
        status = "SUCCEEDED" if result else (parent.status if parent.status in ("FAILED", "CANCELLED") else "FAILED")
        row = RegJob(job_id=job_id, type=job_type, status=status, stage=job_type, result=result,
                     progress=1.0 if result else 0.0, finished_at=datetime.now(timezone.utc))
        session.add(row)
        session.flush()
    return row


def _pipeline_metrics(evaluation: RegEvaluation) -> dict:
    """7.4.8 metrics 칸."""
    metrics = evaluation.metrics or {}
    service = metrics.get("service_metrics") or {}
    return {
        "roc_auc": metrics.get("roc_auc"),
        "false_answer_rate": metrics.get("false_answer_rate"),
        "tpr": metrics.get("tpr"),
        "threshold": evaluation.threshold,
        "precision_auc_drop": metrics.get("precision_auc_drop"),
        "latency_p95_ms": metrics.get("latency_p95_ms"),
        "baselines": evaluation.baselines,
        "pair_roc_auc": metrics.get("pair_roc_auc"),
        "retrieval_success_rate": service.get("retrieval_success_rate"),
        "evidence_hit_rate": service.get("evidence_hit_rate"),
        "test_use_count": evaluation.test_use_count,
    }


def finalize_train(session: Session, job: RegJob) -> None:
    """자동 연결 학습이 끝나면(어떤 상태든): 끝난 변환 · 평가를 기록하고, 평가까지 성공했으면
    등록 조건 확인(시험셋 사용 횟수 +1) → 등록 → 서빙 버전과 비교. 미달이면 HELD(below_target).
    auto_pipeline = false 학습이면 할 일이 없다."""
    from app.api.models import register_evaluation

    result = dict(job.result) if isinstance(job.result, dict) else {}
    pipeline = result.get("pipeline")
    if not isinstance(pipeline, dict):
        return
    if job.export_job_id:  # 변환 단계를 시작했으면 번호가 쓰였다
        _stage_job(session, job.export_job_id, "export", result.get("export"), job)
    if not job.evaluation_id:
        return
    report = result.get("evaluation")
    # 7.4.12 평가 작업과 같은 result 형식({"evaluation": 리포트})
    _stage_job(session, job.evaluation_id, "eval", {"evaluation": report} if report else None, job)
    evaluation = session.get(RegEvaluation, job.evaluation_id)
    if evaluation is None:
        evaluation = RegEvaluation(
            evaluation_id=job.evaluation_id, target={"export_job_id": job.export_job_id},
            **{key: pipeline.get(key) for key in (
                "dataset_version", "validation_set_version", "test_set_version", "retrieval_config_version")})
        session.add(evaluation)
        if report:
            apply_evaluation_report(evaluation, report)
        session.flush()
    if job.model_version:  # 이미 등록까지 끝났다(다시 불려도 결과를 바꾸지 않는다)
        return
    if not report or job.status != "SUCCEEDED":
        if report:
            job.result = {**result, "metrics": _pipeline_metrics(evaluation), "deployable": None}
        return

    deployable = None
    try:
        registered = register_evaluation(session, job.evaluation_id, pipeline.get("memo"))
    except TrainerError as exc:
        if exc.code != Code.REGISTER_HELD:
            raise
        job.status, job.hold_reason = "HELD", "below_target"
        result["hold_failures"] = (exc.data or {}).get("failures")
    else:
        job.model_version = registered["model_version"]
        deployable = registered["deployable"]
        result["compared_with"] = registered["compared_with"]
    job.result = {**result, "metrics": _pipeline_metrics(evaluation), "deployable": deployable}
