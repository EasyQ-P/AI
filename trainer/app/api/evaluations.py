"""7.4.12~7.4.14 평가 · 비교 (T-09, T-10).

- 7.4.12: fp16 변환본(export 작업)을 평가한다. eval-NNNN 작업과 같은 번호의 reg_evaluations 행을 함께 만든다.
  검증셋으로 fp16 하락 · τ를 정하고, 데이터셋에 시험셋이 있으면 τ를 고정한 채 시험셋 지표를 잰다(6.4.8).
  시험셋이 없으면 test_set_version = null(등록 불가). 리포트 파일은 {DATA_ROOT}/evaluations/eval-NNNN.json.
- 7.4.13: 평가 결과. 평가 작업이 실패했으면 607.
- 7.4.14: 아직 뼈대.
"""

from typing import Annotated, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, not_implemented, ok
from app.core.timefmt import to_kst_iso
from app.db import get_session
from app.db.models import RegDataset, RegEvaluation, RegJob
from app.jobs.runner import submit_job

router = APIRouter(tags=["evaluations"])
EVALUATIONS_DIR = "evaluations"


class EvaluationTarget(BaseModel):
    export_job_id: Optional[str] = Field(default=None, min_length=1, max_length=20)
    model_version: Optional[str] = Field(default=None, min_length=1, max_length=20)


class CreateEvaluationRequest(BaseModel):
    target: EvaluationTarget
    dataset_version: str = Field(min_length=1, max_length=20)
    max_fpr: float = Field(default=0.04, gt=0, le=0.5)
    with_baselines: bool = True


def _export_result(session: Session, export_job_id: str) -> dict:
    job = session.get(RegJob, export_job_id)
    if job is None or job.type != "export":
        raise TrainerError(Code.NOT_FOUND, f"export job not found: {export_job_id}")
    result = job.result or {}
    if job.status != "SUCCEEDED" or not result.get("model_uri") or not result.get("checkpoint_uri"):
        raise TrainerError(Code.NOT_FOUND, f"export job has no model: {export_job_id} ({job.status})")
    return result


@router.post("/evaluations", status_code=202)
def create_evaluation(body: CreateEvaluationRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.12 모델 평가 (T-09)"""
    target = body.target
    if (target.export_job_id is None) == (target.model_version is None):
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "target needs exactly one of export_job_id or model_version")
    if target.model_version is not None:
        raise TrainerError(Code.INTERNAL, "not implemented: evaluating a registered model_version")
    export = _export_result(session, target.export_job_id)
    dataset = session.get(RegDataset, body.dataset_version)
    if dataset is None:
        raise TrainerError(Code.NOT_FOUND, f"dataset not found: {body.dataset_version}")

    payload = {
        "export_job_id": target.export_job_id,
        "fp16_dir": export["model_uri"],
        "fp32_dir": export["checkpoint_uri"],
        "dataset_dir": dataset.storage_uri,
        "max_fpr": body.max_fpr,
        "latency_p95_ms": export.get("latency_p95_ms"),
        "dataset_version": dataset.dataset_version,
        "validation_set_version": dataset.validation_set_version,
        "test_set_version": dataset.test_set_version,
        "evaluations_root": str(get_settings().data_root / EVALUATIONS_DIR),
    }

    def add_evaluation(job_session: Session, job_id: str) -> None:
        job_session.add(RegEvaluation(
            evaluation_id=job_id,
            target={"export_job_id": target.export_job_id},
            dataset_version=dataset.dataset_version,
            validation_set_version=dataset.validation_set_version,
            test_set_version=dataset.test_set_version,
            retrieval_config_version=dataset.retrieval_config_version,
        ))

    evaluation_id = submit_job("eval", payload, on_create=add_evaluation)
    job = session.get(RegJob, evaluation_id)
    message = "evaluation queued" if dataset.test_set_version else "validation-only evaluation (no test set)"
    return ok({"evaluation_id": evaluation_id, "status": job.status if job is not None else "QUEUED"}, message)


@router.get("/evaluations/{evaluation_id}")
def get_evaluation(evaluation_id: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.13 평가 결과 (T-09)"""
    evaluation = session.get(RegEvaluation, evaluation_id)
    if evaluation is None:
        raise TrainerError(Code.NOT_FOUND, f"evaluation not found: {evaluation_id}")
    job = session.get(RegJob, evaluation_id)
    status = job.status if job is not None else "SUCCEEDED"
    if status == "FAILED":
        raise TrainerError(Code.EVAL_FAILED, f"evaluation failed: {evaluation_id}",
                           {"evaluation_id": evaluation_id, "status": status,
                            "fault_id": job.fault_id if job is not None else None})
    metrics = evaluation.metrics or {}
    return ok({
        "evaluation_id": evaluation.evaluation_id,
        "status": status,
        "progress": job.progress if job is not None else 1.0,
        "target": evaluation.target,
        "dataset_version": evaluation.dataset_version,
        "validation_set_version": evaluation.validation_set_version,
        "test_set_version": evaluation.test_set_version,
        "retrieval_config_version": evaluation.retrieval_config_version,
        "threshold": evaluation.threshold,
        "valid_auc_fp32": metrics.get("valid_auc_fp32"),
        "valid_auc_fp16": metrics.get("valid_auc_fp16"),
        "precision_auc_drop": metrics.get("precision_auc_drop"),
        "latency_p95_ms": metrics.get("latency_p95_ms"),
        "valid_false_answer_rate": metrics.get("valid_false_answer_rate"),
        "valid_tpr": metrics.get("valid_tpr"),
        "max_fpr": metrics.get("max_fpr"),
        "roc_auc": metrics.get("roc_auc"),
        "false_answer_rate": metrics.get("false_answer_rate"),
        "tpr": metrics.get("tpr"),
        "eval_counts": metrics.get("eval_counts"),
        "escalation_by_label": metrics.get("escalation_by_label"),
        "by_question_source": metrics.get("by_question_source"),
        "pair_roc_auc": metrics.get("pair_roc_auc"),
        "roc_points": evaluation.roc_points or [],
        "service_metrics": metrics.get("service_metrics"),
        "baselines": evaluation.baselines,
        "llm_only": evaluation.llm_only,
        "test_use_count": evaluation.test_use_count,
        "created_at": to_kst_iso(evaluation.created_at),
    })


@router.post("/comparisons")
async def compare_versions() -> dict:
    """7.4.14 두 버전 비교 (T-10)"""
    raise not_implemented("7.4.14")
