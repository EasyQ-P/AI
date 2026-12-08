"""작업이 SUCCEEDED로 끝났을 때 API 프로세스에서 결과를 다른 레지스트리 표로 옮긴다(작업 프로세스는 DB에 쓰지 않는다).

작업 실행기(runner)가 작업 종류별로 부른다. 여러 번 불려도 같은 결과가 되게 쓴다(멱등).
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Code
from app.db.models import RegEvaluation, RegFault, RegJob
from modules.fault import record_fault


def finalize_collection(session: Session, job: RegJob) -> None:
    """수집 작업에서 빠진 항목(result["excluded_items"])을 하나씩 장애 602로 남긴다(7.4.6)."""
    recorded = set(session.scalars(select(RegFault.message).where(RegFault.job_id == job.job_id)))
    for item in (job.result or {}).get("excluded_items") or []:
        message = f"source {item['index']} ({item['name']}): {item['reason']}"
        if message not in recorded:
            record_fault(int(Code.COLLECTION_FAILED), "collect", job.job_id, message, session=session)


def finalize_evaluation(session: Session, job: RegJob) -> None:
    """평가 작업 결과(result["evaluation"]) → reg_evaluations(같은 번호)."""
    evaluation = session.get(RegEvaluation, job.job_id)
    report = dict((job.result or {}).get("evaluation") or {})
    if evaluation is None or not report:
        raise ValueError(f"evaluation result missing: {job.job_id}")
    evaluation.threshold = report.pop("threshold")
    evaluation.roc_points = report.pop("roc_points")
    evaluation.baselines = report.pop("baselines", None)
    evaluation.llm_only = report.pop("llm_only", None)
    evaluation.metrics = report
