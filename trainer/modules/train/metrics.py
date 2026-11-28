"""질문 단위 지표. 질문 점수 = 후보 점수 중 최고값(ch04 4.1). scikit-learn 없이 돈다(CI · 로컬 시험용)."""

import math
from collections.abc import Sequence
from typing import Optional


def roc_auc(labels: Sequence[int], scores: Sequence[float]) -> Optional[float]:
    """ROC-AUC(Mann-Whitney U, 동점은 평균 순위). 한 클래스만 있으면 None."""
    if len(labels) != len(scores):
        raise ValueError("labels and scores differ in length")
    positives = sum(1 for y in labels if y == 1)
    negatives = len(labels) - positives
    if positives == 0 or negatives == 0:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        average = (i + j) / 2 + 1  # 1부터 세는 순위
        for k in range(i, j + 1):
            ranks[order[k]] = average
        i = j + 1
    rank_sum = sum(rank for rank, y in zip(ranks, labels) if y == 1)
    return (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)


def bce_with_logit(logit: float, target: int) -> float:
    """시그모이드 BCE를 넘침 없이 계산한다."""
    return max(logit, 0.0) - logit * target + math.log1p(math.exp(-abs(logit)))


def question_level(logits_per_question: Sequence[Sequence[float]], targets: Sequence[int]) -> dict:
    """질문마다 후보 로짓의 최고값으로 ROC-AUC와 손실(질문 단위 BCE 평균)을 낸다."""
    best = [max(logits) for logits in logits_per_question]
    loss = sum(bce_with_logit(score, target) for score, target in zip(best, targets)) / max(len(best), 1)
    return {"valid_auc": roc_auc(targets, best), "valid_loss": loss, "questions": len(best)}
