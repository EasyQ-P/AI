"""학습 쌍 구성(T-05, ch04 4.2 ②)과 검증셋 질문 단위 입력.

- 학습셋(train.jsonl)은 이미 쌍 단위(질문 1 : 근거 1)다. MIT OCW 답변 가능 질문에는 어려운 오답 쌍이
  pair_id = "{원래 pair_id}:hn{순위}"(순위 1~3)로 붙어 있다. hard_negatives 값만큼 순위 순서로 남긴다.
- 타깃은 target(ANSWERABLE = 1, 나머지 = 0, 3.3.3)을 그대로 쓴다.
- 검증셋(validation.jsonl)은 질문 1개 : 후보 20개다. 판정 모델 평가에는 정답 근거가 후보에 든 답변 가능 질문과
  이관 대상 질문만 쓴다(ch04 4.1). 정답 근거를 검색이 놓친 답변 가능 질문은 뺀다.
이 모듈은 내용을 출력하거나 로그에 남기지 않는다(건수만).
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

HARD_NEGATIVE_SUFFIX = re.compile(r":hn(\d+)$")


@dataclass
class Pair:
    question: str
    evidence: str
    target: int


@dataclass
class PairSet:
    pairs: list[Pair]
    pos_weight: float
    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class EvalQuestion:
    question: str
    evidences: list[str]
    target: int


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _hard_negative_rank(pair_id: str) -> Optional[int]:
    match = HARD_NEGATIVE_SUFFIX.search(pair_id)
    return int(match.group(1)) if match else None


def build_pairs(dataset: Iterable[dict], hard_negatives: int) -> PairSet:
    """(질문, 근거, 0/1) 쌍과 pos_weight(음성 : 양성 쌍 비)를 만든다 (7.4.29 build_pairs).

    어려운 오답 순위를 pair_id에서 읽지 못하면 같은 원래 질문 안에서 나온 순서를 순위로 쓴다.
    """
    if hard_negatives < 0:
        raise ValueError("hard_negatives must be >= 0")
    rows = list(dataset)
    seen_per_base: dict[str, int] = {}
    pairs: list[Pair] = []
    dropped = 0
    for row in rows:
        if row.get("is_hard_negative"):
            pair_id = str(row.get("pair_id", ""))
            base = HARD_NEGATIVE_SUFFIX.sub("", pair_id)
            seen_per_base[base] = seen_per_base.get(base, 0) + 1
            rank = _hard_negative_rank(pair_id) or seen_per_base[base]
            if rank > hard_negatives:
                dropped += 1
                continue
        target = row["target"]
        if target not in (0, 1) or isinstance(target, bool):
            raise ValueError(f"target must be 0 or 1: pair_id={row.get('pair_id')}")
        pairs.append(Pair(row["question_text"], row["evidence_text"], int(target)))

    positives = sum(p.target for p in pairs)
    negatives = len(pairs) - positives
    if positives == 0 or negatives == 0:
        raise ValueError(f"training pairs need both classes: positives={positives}, negatives={negatives}")
    hard_kept = sum(1 for row in rows if row.get("is_hard_negative")) - dropped
    counts = {
        "pairs": len(pairs),
        "positives": positives,
        "negatives": negatives,
        "hard_negatives_kept": hard_kept,
        "hard_negatives_dropped": dropped,
    }
    return PairSet(pairs=pairs, pos_weight=negatives / positives, counts=counts)


def build_eval_questions(rows: Iterable[dict]) -> list[EvalQuestion]:
    """검증 · 시험셋 행을 질문 단위 평가 입력으로 바꾼다. 정답 근거가 후보에 없는 답변 가능 질문은 뺀다."""
    questions = []
    for row in rows:
        target = 1 if row["label"] == "ANSWERABLE" else 0
        if target == 1 and not row.get("gold_in_candidates"):
            continue
        evidences = [candidate["evidence_text"] for candidate in row["candidates"]]
        if not evidences:
            continue
        questions.append(EvalQuestion(row["question_text"], evidences, target))
    return questions
