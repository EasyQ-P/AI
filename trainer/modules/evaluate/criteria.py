"""등록 · 배포 조건(7.4.16, 7.4.14, ch09 9.2). 레지스트리 행이 아니라 평가 지표(dict)만 받는다.

등록 조건: fp16 질문 단위 ROC-AUC ≥ 0.85, 시험셋 오답 즉답률 ≤ 5%, 그 지점 TPR ≥ 0.5,
베이스라인 3종보다 ROC-AUC 높음, fp16 하락 ≤ 0.01, 추론 시간 p95 ≤ 500 ms.
배포 비교: 새 버전이 등록 조건을 만족하고 같은 시험셋에서 ROC-AUC가 기준 버전 이상.
"""

from typing import Any, Optional

from modules.evaluate.baselines import EVALUATORS

MIN_ROC_AUC = 0.85
MAX_FALSE_ANSWER_RATE = 0.05
MIN_TPR = 0.5
MAX_PRECISION_DROP = 0.01
MAX_LATENCY_P95_MS = 500.0
REQUIRED_MAX_FPR = 0.04


def value(metric: Any) -> Optional[float]:
    """{value, ci_low, ci_high} 또는 숫자 → 숫자."""
    if isinstance(metric, dict):
        metric = metric.get("value")
    if isinstance(metric, bool) or not isinstance(metric, (int, float)):
        return None
    return float(metric)


def registration_failures(test_set_version: Optional[str], metrics: dict, baselines: Optional[list]) -> list:
    """등록 조건 미달 항목(비었으면 통과). 값이 없으면 미달로 센다."""
    if not test_set_version:
        return ["test_set: evaluation has no test set (validation-only evaluation)"]
    failures = []
    if value(metrics.get("max_fpr")) != REQUIRED_MAX_FPR:  # τ는 검증셋 FPR 4% 지점이어야 한다(4.3)
        failures.append(f"max_fpr {metrics.get('max_fpr')} != {REQUIRED_MAX_FPR}")
    auc = value(metrics.get("roc_auc"))
    far = value(metrics.get("false_answer_rate"))
    tpr = value(metrics.get("tpr"))
    drop = value(metrics.get("precision_auc_drop"))
    latency = value(metrics.get("latency_p95_ms"))
    if auc is None or auc < MIN_ROC_AUC:
        failures.append(f"roc_auc {auc} < {MIN_ROC_AUC}")
    if far is None or far > MAX_FALSE_ANSWER_RATE:
        failures.append(f"false_answer_rate {far} > {MAX_FALSE_ANSWER_RATE}")
    if tpr is None or tpr < MIN_TPR:
        failures.append(f"tpr {tpr} < {MIN_TPR}")
    if drop is None or drop > MAX_PRECISION_DROP:
        failures.append(f"precision_auc_drop {drop} > {MAX_PRECISION_DROP}")
    if latency is None or latency > MAX_LATENCY_P95_MS:
        failures.append(f"latency_p95_ms {latency} > {MAX_LATENCY_P95_MS}")
    by_evaluator = {b.get("evaluator"): b for b in baselines or [] if isinstance(b, dict)}
    for evaluator in EVALUATORS:
        base_auc = value((by_evaluator.get(evaluator) or {}).get("roc_auc"))
        if base_auc is None:
            failures.append(f"baseline {evaluator} missing")
        elif auc is None or auc <= base_auc:
            failures.append(f"roc_auc {auc} <= baseline {evaluator} {base_auc}")
    return failures


def compare(candidate_failures: list, candidate_metrics: dict, base_metrics: dict) -> tuple:
    """(deployable, 사유 목록). 새 버전이 등록 조건을 만족하고 ROC-AUC가 기준 버전 이상이어야 한다."""
    reasons = list(candidate_failures)
    cand_auc = value(candidate_metrics.get("roc_auc"))
    base_auc = value(base_metrics.get("roc_auc"))
    if cand_auc is None or base_auc is None or cand_auc < base_auc:
        reasons.append(f"roc_auc {cand_auc} < base {base_auc}")
    return not reasons, reasons
