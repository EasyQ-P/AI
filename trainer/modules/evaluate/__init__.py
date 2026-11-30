"""평가모듈 (L2) — T-09, T-10. 담당: 최의찬, 엄윤종.

- select_threshold: 검증셋 FPR ≤ max_fpr를 만족하는 가장 낮은 τ (4.3)
- evaluate_validation: 검증셋 부분(6.4.8 1 · 2) — fp32 · fp16 질문 단위 AUC, fp16 하락, τ, roc_points
  시험셋 부분(지표 · 베이스라인)은 시험셋이 나온 뒤(design-changes 15번)
점수는 시그모이드 확률(0~1)로 바꿔 τ를 정한다(서빙도 같은 확률을 τ와 비교한다).
torch 부분은 modules.inference.torch_scorer에 있고, 이 파일은 torch 없이 import된다.
"""

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from modules.train.metrics import roc_auc
from modules.train.pairs import EvalQuestion, build_eval_questions, read_jsonl

VALIDATION_FILE = "validation.jsonl"
SCORE_CHUNK = 640  # 중단 확인 · 진행률 보고 단위(쌍 수)
MAX_DROP = 0.01    # fp16 허용 하락폭(4.3)


def select_threshold(scores: list[float], labels: list[int], max_fpr: float = 0.04) -> float:
    """질문별 최고 점수 · 라벨로 검증셋 FPR ≤ max_fpr를 만족하는 가장 낮은 τ를 고른다.

    점수가 τ와 같으면 답변으로 본다. 만족하는 값이 없으면 최고 점수 바로 위의 값을 돌려줘
    모든 질문을 이관한다(4.3). inf를 쓰지 않으므로 JSON · manifest에 그대로 넣을 수 있다.
    """
    if len(scores) != len(labels):  # 3.9에는 zip(strict=True)가 없다
        raise ValueError("scores and labels must have the same length")
    pairs = sorted(zip(scores, labels), reverse=True)
    negatives = sum(1 for _, y in pairs if y == 0)
    if negatives == 0:
        return min(scores)
    best = math.nextafter(pairs[0][0], math.inf)
    fp = 0
    for i, (s, y) in enumerate(pairs):
        if y == 0:
            fp += 1
        if fp / negatives > max_fpr:
            break
        if i + 1 == len(pairs) or pairs[i + 1][0] < s:
            best = s
    return best


class Scorer(Protocol):
    def score(self, items: Sequence[tuple[str, str]]) -> list[float]: ...

    def close(self) -> None: ...


class ScorerFactory(Protocol):
    def open(self, model_dir: Path, precision: str) -> Scorer: ...


def _default_factory() -> ScorerFactory:
    from modules.inference.torch_scorer import TorchScorerFactory  # torch는 평가 때만 import

    return TorchScorerFactory()


def sigmoid(logit: float) -> float:
    if logit >= 0:
        return 1.0 / (1.0 + math.exp(-logit))
    z = math.exp(logit)
    return z / (1.0 + z)


def rates_at(scores: Sequence[float], labels: Sequence[int], tau: float) -> tuple[float, float]:
    """τ에서 (FPR = 이관 대상 중 답한 비율, TPR = 답변 가능 중 답한 비율). 점수가 τ와 같으면 답한다."""
    positives = sum(1 for y in labels if y == 1)
    negatives = len(labels) - positives
    fp = sum(1 for s, y in zip(scores, labels) if y == 0 and s >= tau)
    tp = sum(1 for s, y in zip(scores, labels) if y == 1 and s >= tau)
    return (fp / negatives if negatives else 0.0, tp / positives if positives else 0.0)


def roc_points(scores: Sequence[float], labels: Sequence[int]) -> list[dict]:
    """점수값마다 (fpr · tpr · threshold). 높은 τ부터, 첫 점은 아무것도 답하지 않는 지점."""
    positives = sum(1 for y in labels if y == 1)
    negatives = len(labels) - positives
    pairs = sorted(zip(scores, labels), reverse=True)
    # threshold는 반올림하지 않는다(첫 점은 최고점 바로 위라 반올림하면 최고점과 같아진다)
    points = [{"fpr": 0.0, "tpr": 0.0, "threshold": math.nextafter(pairs[0][0], math.inf) if pairs else 1.0}]
    tp = fp = 0
    for i, (score, label) in enumerate(pairs):
        if label == 1:
            tp += 1
        else:
            fp += 1
        if i + 1 == len(pairs) or pairs[i + 1][0] < score:
            points.append({
                "fpr": round(fp / negatives, 6) if negatives else 0.0,
                "tpr": round(tp / positives, 6) if positives else 0.0,
                "threshold": score,
            })
    return points


def _question_scores(scorer: Scorer, questions: Sequence[EvalQuestion],
                     on_chunk: Callable[[int], None]) -> list[float]:
    """질문마다 후보 로짓 최고값의 시그모이드 확률."""
    items = [(q.question, e) for q in questions for e in q.evidences]
    logits: list[float] = []
    for start in range(0, len(items), SCORE_CHUNK):
        logits.extend(scorer.score(items[start:start + SCORE_CHUNK]))
        on_chunk(min(start + SCORE_CHUNK, len(items)))
    out, start = [], 0
    for q in questions:
        out.append(sigmoid(max(logits[start:start + len(q.evidences)])))
        start += len(q.evidences)
    return out


def evaluate_validation(
    fp16_dir: Path,
    fp32_dir: Path,
    dataset_dir: Path,
    max_fpr: float = 0.04,
    *,
    factory: Optional[ScorerFactory] = None,
    report: Optional[Callable[..., None]] = None,
    check_cancel: Optional[Callable[[], None]] = None,
) -> dict[str, Any]:
    """검증셋으로 fp32 대비 fp16 하락을 확인하고 fp16 점수로 τ를 정한다 (6.4.8 1 · 2)."""
    report = report or (lambda **_: None)
    check_cancel = check_cancel or (lambda: None)
    factory = factory or _default_factory()
    questions = build_eval_questions(read_jsonl(Path(dataset_dir) / VALIDATION_FILE))
    labels = [q.target for q in questions]
    if len(set(labels)) < 2:
        raise ValueError("validation set needs both answerable and escalation questions")
    total = 2 * sum(len(q.evidences) for q in questions)

    scores: dict[str, list[float]] = {}
    done_before = 0
    for precision, model_dir in (("fp32", fp32_dir), ("fp16", fp16_dir)):
        check_cancel()
        scorer = factory.open(Path(model_dir), precision)
        try:
            def on_chunk(done: int, offset: int = done_before) -> None:
                report(progress=min((offset + done) / total, 0.99))
                check_cancel()

            scores[precision] = _question_scores(scorer, questions, on_chunk)
        finally:
            scorer.close()
        done_before = total // 2

    auc32 = roc_auc(labels, scores["fp32"])
    auc16 = roc_auc(labels, scores["fp16"])
    tau = select_threshold(scores["fp16"], labels, max_fpr)
    fpr, tpr = rates_at(scores["fp16"], labels, tau)
    drop = auc32 - auc16
    return {
        "valid_auc_fp32": round(auc32, 6),
        "valid_auc_fp16": round(auc16, 6),
        "precision_auc_drop": round(drop, 6),
        "precision_ok": drop <= MAX_DROP,
        "threshold": tau,
        "max_fpr": max_fpr,
        "valid_false_answer_rate": round(fpr, 6),
        "valid_tpr": round(tpr, 6),
        "eval_counts": {
            "answerable_in_candidates": sum(labels),
            "escalation_targets": len(labels) - sum(labels),
        },
        "roc_points": roc_points(scores["fp16"], labels),
    }


def evaluate(model, dataset_version: str, max_fpr: float = 0.04):
    """EvalReport(τ · roc_auc · false_answer_rate · tpr · roc_points · service_metrics).

    시험셋 부분은 시험셋이 나온 뒤 구현한다. 지금은 evaluate_validation(검증셋 부분)만 있다.
    """
    raise NotImplementedError


def run_baselines(dataset_version: str, llm_model_id: str, prompt_version: str):
    """베이스라인 3종 결과와 τ_LLM."""
    raise NotImplementedError
