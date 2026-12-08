"""7.4.16~7.4.20 모델 버전 (T-12, T-15, T-16).

- 7.4.17 · 7.4.18: worker가 1시간마다(API-60 동기화) 부른다. 목록에 없는 버전은 서비스가 DELETED로 바꾸므로
  status를 주지 않으면 DELETED 버전까지 모두 돌려준다. 지표는 등록 때 만든 manifest(7.4.16)에서 읽고,
  없으면 그 평가(reg_evaluations)에서 읽는다.
- 7.4.19: 메모만 바꾼다(삭제된 버전도 기록이므로 허용).
- 7.4.20: 현재 서빙 버전과 직전 서빙 버전은 610. 레지스트리 행(지표 기록)은 남기고 status = DELETED,
  모델 패키지 폴더는 DATA_ROOT/models 안에 있을 때만 지운다.
- 7.4.16: 시험셋 평가가 등록 조건(modules.evaluate.criteria)을 만족하면 변환본을 models/judge-vN으로 복사하고
  manifest.json(4.4)을 쓴다. 그 평가가 처음 등록 판단에 쓰이면 통과 여부와 관계없이 시험셋 사용 횟수를 1 올린다.
  미달이면 615(result_msg · data.failures에 미달 항목). 서빙 중인 버전이 있으면 같은 시험셋으로 비교해 deployable.
"""

import json
import logging
import shutil
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Code, TrainerError, ok
from app.core.timefmt import to_kst_iso
from app.core.trainlog import log_event
from app.db import get_session
from app.db.models import RegDeployment, RegEvaluation, RegJob, RegModel, RegTestSet
from app.deploy_rules import compare_models, serving_custom_version
from app.serving import latest_deployment
from modules.evaluate.criteria import registration_failures, value
from modules.export import sha256_file

WEIGHTS_FILE = "model.safetensors"
MANIFEST_FILE = "manifest.json"
TRAIN_META_FILE = "train_meta.json"

logger = logging.getLogger(__name__)

router = APIRouter(tags=["models"])

MODELS_DIR = "models"
METRIC_KEYS = ("roc_auc", "false_answer_rate", "tpr", "precision_auc_drop", "latency_p95_ms")


class UpdateMemoRequest(BaseModel):
    memo: Optional[str] = Field(default=None, max_length=500)


def _get_model(session: Session, model_version: str) -> RegModel:
    model = session.get(RegModel, model_version)
    if model is None:
        raise TrainerError(Code.NOT_FOUND, f"model not found: {model_version}")
    return model


def _serving_version(deployment: Optional[RegDeployment]) -> Optional[str]:
    if deployment is None or deployment.mode != "CUSTOM":
        return None
    return deployment.serving_version


def _metrics(model: RegModel, evaluation: Optional[RegEvaluation]) -> dict:
    """manifest.metrics를 먼저 보고, 없는 값은 평가 결과에서 채운다."""
    manifest = model.manifest if isinstance(model.manifest, dict) else {}
    from_manifest = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    from_eval = evaluation.metrics if evaluation is not None and isinstance(evaluation.metrics, dict) else {}
    return {key: from_manifest.get(key, from_eval.get(key)) for key in METRIC_KEYS}


def _test_set_version(model: RegModel, evaluation: Optional[RegEvaluation]) -> Optional[str]:
    manifest = model.manifest if isinstance(model.manifest, dict) else {}
    if manifest.get("test_set_version"):
        return manifest["test_set_version"]
    return evaluation.test_set_version if evaluation is not None else None


def _train_curve(session: Session, model: RegModel, evaluation: Optional[RegEvaluation]) -> list:
    """학습 곡선: 평가 대상 변환 작업 → 그 학습 작업의 curve. 자동 연결 학습이면 model_version이 같은 학습 작업."""
    train_job = session.scalars(
        select(RegJob).where(RegJob.type == "train", RegJob.model_version == model.model_version).limit(1)
    ).first()
    if train_job is None and evaluation is not None and isinstance(evaluation.target, dict):
        export_job = session.get(RegJob, evaluation.target.get("export_job_id") or "")
        result = export_job.result if export_job is not None and isinstance(export_job.result, dict) else {}
        train_job_id = result.get("train_job_id")
        if isinstance(train_job_id, str):
            train_job = session.get(RegJob, train_job_id)
    if train_job is None or not isinstance(train_job.curve, list):
        return []
    return train_job.curve


class RegisterModelRequest(BaseModel):
    evaluation_id: str = Field(min_length=1, max_length=20)
    memo: Optional[str] = Field(default=None, max_length=500)


def _next_version(session: Session) -> str:
    versions = session.scalars(select(RegModel.model_version)).all()
    numbers = [int(v.rsplit("-v", 1)[1]) for v in versions if v.rsplit("-v", 1)[-1].isdigit()]
    return f"judge-v{max(numbers, default=0) + 1}"


def _train_dataset_version(export: dict, evaluation: RegEvaluation) -> str:
    """학습에 쓴 데이터셋 버전: 체크포인트의 train_meta.json. 없으면 평가 데이터셋 버전."""
    try:
        meta = json.loads((Path(export["checkpoint_uri"]) / TRAIN_META_FILE).read_text(encoding="utf-8"))
        if isinstance(meta.get("dataset_version"), str):
            return meta["dataset_version"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return evaluation.dataset_version


def _build_package(export: dict, version: str, manifest: dict) -> Path:
    """변환본 폴더를 models/judge-vN으로 복사하고 manifest.json을 쓴다. 임시 폴더에 만든 뒤 이름을 바꾼다."""
    models_root = get_settings().data_root / MODELS_DIR
    final = models_root / version
    if final.exists():
        raise TrainerError(Code.MODEL_STATE, f"model package already exists: {version}")
    tmp = models_root / f".{version}.tmp"
    try:
        if tmp.exists():
            shutil.rmtree(tmp)
        shutil.copytree(export["model_uri"], tmp)
        expected = export.get("artifact_sha256")
        if expected and sha256_file(tmp / WEIGHTS_FILE) != expected:
            raise TrainerError(Code.INTERNAL, f"weights checksum mismatch: {export.get('model_uri')}")
        (tmp / MANIFEST_FILE).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.rename(final)
    except OSError as exc:
        raise TrainerError(Code.INTERNAL, f"model package copy failed: {type(exc).__name__}") from None
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return final


@router.post("/models")
def register_model(body: RegisterModelRequest, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.16 모델 버전 등록 (T-12)"""
    return ok(register_evaluation(session, body.evaluation_id, body.memo))


def register_evaluation(session: Session, evaluation_id: str, memo: Optional[str]) -> dict:
    """등록 조건 확인(시험셋 사용 횟수) → 등록 → 서빙 버전과 비교. 7.4.16과 자동 연결 학습(7.4.7)이 같이 쓴다.

    미달이면 TrainerError(615, data.failures · test_use_count). 성공하면 7.4.16 응답 data.
    """
    evaluation = session.get(RegEvaluation, evaluation_id)
    job = session.get(RegJob, evaluation_id)
    if evaluation is None or job is None or job.status != "SUCCEEDED":
        raise TrainerError(Code.NOT_FOUND, f"succeeded evaluation not found: {evaluation_id}")
    export_job_id = (evaluation.target or {}).get("export_job_id")
    export_job = session.get(RegJob, export_job_id or "")
    export = export_job.result if export_job is not None and isinstance(export_job.result, dict) else {}
    if not export.get("model_uri"):
        raise TrainerError(Code.NOT_FOUND, f"evaluation is not of an fp16 export: {evaluation_id}")
    # 같은 변환본(같은 가중치)의 평가들: 이미 등록됐으면 610, 시험셋 사용 횟수는 모델 하나에 한 번만 센다
    same_export = [e for e in session.scalars(select(RegEvaluation)).all()
                   if isinstance(e.target, dict) and e.target.get("export_job_id") == export_job_id]
    same_ids = [e.evaluation_id for e in same_export]
    registered = session.scalars(select(RegModel.model_version)
                                 .where(RegModel.evaluation_id.in_(same_ids))).first()
    if registered is not None:
        raise TrainerError(Code.MODEL_STATE, f"{export_job_id} already registered as {registered}")

    # 그 모델이 그 시험셋으로 처음 등록 판단을 받으면 통과 여부와 관계없이 시험셋 사용 횟수를 1 올린다(7.4.16).
    # 같은 변환본을 다시 평가한 경우(베이스라인을 붙인 재평가 등)는 앞서 센 값을 그대로 쓴다(9.2)
    if evaluation.test_set_version and evaluation.test_use_count is None:
        counted = [e.test_use_count for e in same_export
                   if e.test_set_version == evaluation.test_set_version and e.test_use_count is not None]
        if counted:
            evaluation.test_use_count = max(counted)
        else:
            test_set = session.get(RegTestSet, evaluation.test_set_version)
            test_set.test_use_count += 1
            evaluation.test_use_count = test_set.test_use_count
        session.commit()
    metrics = evaluation.metrics or {}
    failures = registration_failures(evaluation.test_set_version, metrics, evaluation.baselines)
    if failures:
        log_event("model.register_held", "registration conditions not met", level="WARN",
                  code=str(int(Code.REGISTER_HELD)), job_id=evaluation.evaluation_id,
                  meta={"test_set_version": evaluation.test_set_version, "test_use_count": evaluation.test_use_count,
                        "hold_reason": "below_target", "failures": failures})
        raise TrainerError(Code.REGISTER_HELD, "register held: " + "; ".join(failures),
                           {"failures": failures, "test_use_count": evaluation.test_use_count})

    version = _next_version(session)
    manifest = {
        "model_version": version,
        "dataset_version": _train_dataset_version(export, evaluation),
        "evaluation_dataset_version": evaluation.dataset_version,
        "validation_set_version": evaluation.validation_set_version,
        "test_set_version": evaluation.test_set_version,
        "retrieval_config_version": evaluation.retrieval_config_version,
        "format": "pytorch-fp16",
        "threshold": evaluation.threshold,
        "metrics": {key: value(metrics.get(key)) for key in METRIC_KEYS},
        "metrics_ci": {key: metrics.get(key) for key in ("roc_auc", "false_answer_rate", "tpr")},
        "baselines": [{k: b.get(k) for k in ("evaluator", "roc_auc", "false_answer_rate", "tpr", "threshold")}
                      for b in evaluation.baselines or []],
        "llm_only": evaluation.llm_only,
        "test_use_count": evaluation.test_use_count,
        "evaluation_id": evaluation.evaluation_id,
        "export_job_id": export_job_id,
        "train_job_id": export.get("train_job_id"),
        "artifact_sha256": export.get("artifact_sha256"),
    }
    serving = serving_custom_version(session)
    compared_with, deployable = None, True
    package = _build_package(export, version, manifest)
    model = RegModel(model_version=version, dataset_version=manifest["dataset_version"],
                     evaluation_id=evaluation.evaluation_id, artifact_uri=str(package), manifest=manifest,
                     threshold=evaluation.threshold, status="REGISTERED", deployable=True, memo=memo)
    session.add(model)
    session.flush()
    if serving is not None:  # 서빙 중인 모델과 같은 시험셋으로 비교(7.4.14 기준)
        compared_with = serving
        deployable = compare_models(session, session.get(RegModel, serving), model)["deployable"]
    model.deployable, model.compared_with = deployable, compared_with
    session.commit()
    log_event("model.registered", "model version registered", job_id=evaluation.evaluation_id,
              meta={"model_version": version, "model_format": "pytorch-fp16",
                    "test_set_version": evaluation.test_set_version, "test_use_count": evaluation.test_use_count,
                    "deployable": deployable, "compared_with": compared_with})
    return {"model_version": version, "artifact_uri": str(package), "manifest": manifest,
            "status": "REGISTERED", "deployable": deployable, "compared_with": compared_with}


@router.get("/models")
def list_models(
    session: Annotated[Session, Depends(get_session)],
    status: Optional[Literal["REGISTERED", "DELETED"]] = None,
) -> dict:
    """7.4.17 모델 버전 목록 (T-15)"""
    query = select(RegModel).order_by(RegModel.created_at.desc(), RegModel.model_version.desc())
    if status is not None:
        query = query.where(RegModel.status == status)
    models = session.scalars(query).all()
    evaluations = {
        e.evaluation_id: e
        for e in session.scalars(
            select(RegEvaluation).where(RegEvaluation.evaluation_id.in_([m.evaluation_id for m in models]))
        )
    } if models else {}
    serving = _serving_version(latest_deployment(session))

    items = []
    for model in models:
        evaluation = evaluations.get(model.evaluation_id)
        items.append({
            "model_version": model.model_version,
            "dataset_version": model.dataset_version,
            "test_set_version": _test_set_version(model, evaluation),
            **_metrics(model, evaluation),
            "threshold": model.threshold,
            "status": model.status,
            "serving": model.model_version == serving,
            "served_before": model.served_before,
            "deployable": model.deployable,
            "compared_with": model.compared_with,
            "memo": model.memo,
            "created_at": to_kst_iso(model.created_at),
        })
    return ok({"models": items})


@router.get("/models/{model_version}")
def get_model(model_version: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.18 모델 버전 상세 (T-15)"""
    model = _get_model(session, model_version)
    evaluation = session.get(RegEvaluation, model.evaluation_id)
    manifest = dict(model.manifest) if isinstance(model.manifest, dict) else {}
    manifest.setdefault("model_version", model.model_version)
    return ok({
        "manifest": manifest,
        "evaluation_id": model.evaluation_id,
        "roc_points": (evaluation.roc_points if evaluation is not None else None) or [],
        "train_curve": _train_curve(session, model, evaluation),
        "baselines": (evaluation.baselines if evaluation is not None else None) or [],
        "deployable": model.deployable,
        "compared_with": model.compared_with,
        "artifact_uri": model.artifact_uri,
        "status": model.status,
    })


@router.patch("/models/{model_version}")
def update_model_memo(
    model_version: str,
    body: UpdateMemoRequest,
    session: Annotated[Session, Depends(get_session)],
) -> dict:
    """7.4.19 버전 메모 수정 (T-16)"""
    model = _get_model(session, model_version)
    model.memo = body.memo
    session.commit()
    return ok({"model_version": model.model_version, "memo": model.memo})


def _package_dir(artifact_uri: str) -> Optional[Path]:
    """DATA_ROOT/models 아래의 폴더일 때만 경로를 돌려준다(그 밖은 지우지 않는다)."""
    models_root = (get_settings().data_root / MODELS_DIR).resolve()
    try:
        path = Path(artifact_uri).resolve()
        if not path.relative_to(models_root).parts:
            return None
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return path


@router.delete("/models/{model_version}")
def delete_model(model_version: str, session: Annotated[Session, Depends(get_session)]) -> dict:
    """7.4.20 버전 삭제 (T-16)"""
    model = _get_model(session, model_version)
    if model.status == "DELETED":
        return ok({"model_version": model.model_version, "status": "DELETED"}, "already deleted")

    deployment = latest_deployment(session)
    if deployment is not None and model.model_version in (deployment.serving_version, deployment.previous_version):
        raise TrainerError(Code.MODEL_STATE, f"serving or previous serving version cannot be deleted: {model_version}")

    model.status = "DELETED"
    session.commit()

    # 레지스트리를 먼저 DELETED로 바꾼 뒤 패키지를 지운다. 지우지 못하면 폴더만 남고(로그), 서빙 대상은 되지 않는다.
    removed = False
    package = _package_dir(model.artifact_uri)
    if package is None:
        logger.warning("model package outside DATA_ROOT/models, not removed: %s", model.model_version)
    elif package.is_dir():
        try:
            shutil.rmtree(package)
            removed = True
        except OSError as exc:
            logger.warning("model package removal failed: %s (%s)", model.model_version, type(exc).__name__)
    return ok({"model_version": model.model_version, "status": "DELETED", "package_removed": removed})
