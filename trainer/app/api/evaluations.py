"""7.4.12~7.4.14 평가 · 비교 (T-09, T-10).

- 7.4.12: fp16 변환본(export 작업)을 평가한다. eval-NNNN 작업과 같은 번호의 reg_evaluations 행을 함께 만든다.
  검증셋으로 fp16 하락 · τ를 정하고, 데이터셋에 시험셋이 있으면 τ를 고정한 채 시험셋 지표를 잰다(6.4.8).
  시험셋이 없으면 test_set_version = null(등록 불가). 리포트 파일은 {DATA_ROOT}/evaluations/eval-NNNN.json.
  with_baselines면 베이스라인 3종도 같은 시험셋으로 잰다: ②는 학과 서버 GPU, ①③은 로컬 점수 파일
  (baseline_scores_path, design-changes 18번). 같은 검증 · 시험셋의 이전 결과가 있으면 재사용한다.
- 7.4.13: 평가 결과. 평가 작업이 실패했으면 607.
- 7.4.14: 같은 시험셋의 두 버전 평가를 비교한다. 어느 한쪽에 그 시험셋 평가가 없으면 deployable = false와
  "먼저 평가" 사유를 돌려준다(설계서의 자동 평가는 design-changes 19번).
"""

import json
from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, ok
from app.core.timefmt import to_kst_iso
from app.db import get_session
from app.db.models import RegDataset, RegEvaluation, RegJob, RegModel, RegTestSet
from app.deploy_rules import compare_models
from app.jobs.runner import submit_job
from modules.evaluate.baselines import EVALUATORS, FILE_EVALUATORS
from modules.train.config import DEFAULT_CONFIG

router = APIRouter(tags=["evaluations"])
EVALUATIONS_DIR = "evaluations"
DEFAULT_MAX_FPR = 0.04
DEFAULT_LLM_MODEL_ID = "claude-sonnet-5-5"
DEFAULT_LLM_PROMPT_VERSION = "llm-only-v1"


class EvaluationTarget(BaseModel):
    export_job_id: Optional[str] = Field(default=None, min_length=1, max_length=20)
    model_version: Optional[str] = Field(default=None, min_length=1, max_length=20)


class CreateEvaluationRequest(BaseModel):
    target: EvaluationTarget
    dataset_version: str = Field(min_length=1, max_length=20)
    max_fpr: float = Field(default=DEFAULT_MAX_FPR, gt=0, le=0.5)
    with_baselines: bool = True
    # ①③ 로컬 점수 파일(design-changes 18번). DATA_ROOT/upload 안에 둔다. 없으면 이전 평가 결과를 재사용한다
    baseline_scores_path: Optional[str] = Field(default=None, min_length=1, max_length=500)
    # ③ 재사용 기준(점수 파일이 없을 때). 서비스 LLM_ONLY 모델 ID와 같게 둔다
    llm_model_id: str = Field(default=DEFAULT_LLM_MODEL_ID, min_length=1, max_length=100)
    llm_prompt_version: str = Field(default=DEFAULT_LLM_PROMPT_VERSION, min_length=1, max_length=40)


def _score_file(path: str) -> tuple:
    """점수 파일 위치를 확인하고 (경로, 들어 있는 평가자)를 돌려준다. 내용 검사는 평가 작업이 한다."""
    upload_root = (get_settings().data_root / "upload").resolve()
    try:
        resolved = Path(path).resolve()
        resolved.relative_to(upload_root)
    except (OSError, ValueError):
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "baseline_scores_path must be inside DATA_ROOT/upload") from None
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "baseline_scores_path is not a readable JSON file") from None
    if not isinstance(data, dict):
        raise TrainerError(Code.PARAM_OUT_OF_RANGE, "baseline score file must be a JSON object")
    return str(resolved), {name for name in FILE_EVALUATORS if data.get(name) is not None}


def _reusable(session: Session, dataset: RegDataset) -> list:
    """같은 검증 · 시험셋 버전으로 끝난 이전 평가들의 (evaluation_id, 베이스라인 목록), 최근 것부터(6.4.8 재사용)."""
    rows = session.execute(
        select(RegEvaluation.evaluation_id, RegEvaluation.baselines)
        .join(RegJob, RegJob.job_id == RegEvaluation.evaluation_id)
        .where(RegJob.status == "SUCCEEDED",
               RegEvaluation.validation_set_version == dataset.validation_set_version,
               RegEvaluation.test_set_version == dataset.test_set_version,
               RegEvaluation.baselines.is_not(None))
        .order_by(RegEvaluation.created_at.desc(), RegEvaluation.evaluation_id.desc())
    ).all()
    return [(evaluation_id, baselines) for evaluation_id, baselines in rows]


def _baseline_spec(session: Session, body: "CreateEvaluationRequest", dataset: RegDataset, export: dict) -> dict:
    train_job = session.get(RegJob, export.get("train_job_id") or "")
    base_model = ((train_job.config if train_job is not None else None) or {}).get("base_model") \
        or DEFAULT_CONFIG["base_model"]
    return baseline_spec(session, dataset, base_model, body.max_fpr, body.llm_model_id, body.llm_prompt_version,
                         body.baseline_scores_path)


def baseline_spec(session: Session, dataset: RegDataset, base_model: str, max_fpr: float = DEFAULT_MAX_FPR,
                  llm_model_id: str = DEFAULT_LLM_MODEL_ID, llm_prompt_version: str = DEFAULT_LLM_PROMPT_VERSION,
                  baseline_scores_path: Optional[str] = None) -> dict:
    """이번에 새로 잴 베이스라인과 재사용할 베이스라인을 정한다. 7.4.12와 자동 연결 학습(7.4.7)이 같이 쓴다.

    ①③은 점수 파일에 있으면 새로 재고, 없으면 같은 검증 · 시험셋의 이전 결과를 재사용한다.
    ②는 같은 검증 · 시험셋 · 같은 기반 모델의 이전 결과가 있으면 재사용하고, 없으면 GPU로 잰다.
    """
    score_path, from_file = _score_file(baseline_scores_path) if baseline_scores_path else (None, set())
    previous = _reusable(session, dataset)
    reused, pretrained_dir = [], None
    for evaluator in EVALUATORS:
        if evaluator in from_file:
            continue
        found = None
        for evaluation_id, baselines in previous:
            for entry in baselines or []:
                if entry.get("evaluator") != evaluator or entry.get("max_fpr") != max_fpr:
                    continue  # τ 선정 규칙(max_fpr)이 같아야 재사용한다
                config = entry.get("config") or {}
                if evaluator == "PRETRAINED" and config.get("base_model") != base_model:
                    continue
                # ③은 서비스가 지금 쓰는 프롬프트 버전 · 모델 ID와 같아야 재사용한다(9.2)
                if evaluator == "SONNET_ONLY" and (config.get("llm_prompt_version") != llm_prompt_version
                                                   or config.get("llm_model_id") != llm_model_id):
                    continue
                found = {**entry, "reused": True, "reused_from": entry.get("reused_from") or evaluation_id}
                break
            if found:
                break
        if found:
            reused.append(found)
        elif evaluator == "PRETRAINED":
            pretrained_dir = base_model
    return {"pretrained_dir": pretrained_dir, "base_model": base_model,
            "baseline_scores_path": score_path, "reused": reused}


def dataset_eval_payload(dataset: RegDataset, max_fpr: float) -> dict:
    """평가 작업 입력 중 데이터셋 부분(7.4.12 · 자동 연결 학습 공통)."""
    return {
        "dataset_dir": dataset.storage_uri,
        "max_fpr": max_fpr,
        "dataset_version": dataset.dataset_version,
        "validation_set_version": dataset.validation_set_version,
        "test_set_version": dataset.test_set_version,
        "retrieval_config_version": dataset.retrieval_config_version,
        "evaluations_root": str(get_settings().data_root / EVALUATIONS_DIR),
    }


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
        "latency_p95_ms": export.get("latency_p95_ms"),
        **dataset_eval_payload(dataset, body.max_fpr),
    }
    if body.with_baselines and dataset.test_set_version:  # 베이스라인은 시험셋으로 잰다
        payload["baselines"] = _baseline_spec(session, body, dataset, export)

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


class CompareRequest(BaseModel):
    base_version: str = Field(min_length=1, max_length=20)
    candidate_version: str = Field(min_length=1, max_length=20)
    test_set_version: Optional[str] = Field(default=None, min_length=1, max_length=20)


@router.post("/comparisons")
def compare_versions(body: CompareRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.14 두 버전 비교 (T-10). 시험셋 사용 횟수는 올리지 않는다."""
    models = {}
    for version in (body.base_version, body.candidate_version):
        model = session.get(RegModel, version)
        if model is None:
            raise TrainerError(Code.NOT_FOUND, f"model not found: {version}")
        models[version] = model
    if body.test_set_version is not None and session.get(RegTestSet, body.test_set_version) is None:
        raise TrainerError(Code.NOT_FOUND, f"test set not found: {body.test_set_version}")
    return ok(compare_models(session, models[body.base_version], models[body.candidate_version],
                             body.test_set_version))
