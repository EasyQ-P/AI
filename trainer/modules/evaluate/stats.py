"""평가 통계: 95% 오차 범위(9.2). 표준 라이브러리만 쓴다(CI · 로컬 시험용).

- 비율(오답 즉답률 · TPR): 윌슨 구간. 비율이 0이나 1 근처여도 범위가 0~1을 벗어나지 않는다.
- ROC-AUC: 층화 부트스트랩(답변 가능 · 이관 대상을 따로 복원 추출, 고정 시드라 다시 돌려도 같다).
"""

import math
import random
from collections.abc import Sequence
from typing import Optional

from modules.train.metrics import roc_auc

Z95 = 1.959963984540054
BOOTSTRAP_ROUNDS = 1000
BOOTSTRAP_SEED = 0


def r6(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 6)


def wilson(k: int, n: int, z: float = Z95) -> dict:
    """k/n과 윌슨 95% 구간. n = 0이면 값 · 구간 모두 None."""
    if n == 0:
        return {"value": None, "ci_low": None, "ci_high": None}
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {"value": r6(p), "ci_low": r6(max(0.0, centre - half)), "ci_high": r6(min(1.0, centre + half))}


def auc_with_ci(labels: Sequence[int], scores: Sequence[float],
                rounds: int = BOOTSTRAP_ROUNDS, seed: int = BOOTSTRAP_SEED) -> dict:
    """ROC-AUC와 층화 부트스트랩 95% 백분위 구간. 한 클래스만 있으면 모두 None."""
    value = roc_auc(labels, scores)
    if value is None:
        return {"value": None, "ci_low": None, "ci_high": None}
    pos = [s for s, y in zip(scores, labels) if y == 1]
    neg = [s for s, y in zip(scores, labels) if y != 1]
    rng = random.Random(seed)
    sample_labels = [1] * len(pos) + [0] * len(neg)
    aucs = []
    for _ in range(rounds):
        sample = [rng.choice(pos) for _ in pos] + [rng.choice(neg) for _ in neg]
        aucs.append(roc_auc(sample_labels, sample))
    aucs.sort()
    low = aucs[int(math.floor(0.025 * (rounds - 1)))]
    high = aucs[int(math.ceil(0.975 * (rounds - 1)))]
    return {"value": r6(value), "ci_low": r6(low), "ci_high": r6(high)}
