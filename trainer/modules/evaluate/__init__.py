"""평가모듈 (L2) — T-09, T-10. 담당: 최의찬, 엄윤종.

- select_threshold: 검증셋 FPR ≤ max_fpr를 만족하는 가장 낮은 τ (4.3)
- evaluate: 6.4.8 1~3 — 검증셋 fp32 · fp16 AUC · fp16 하락 · τ, 시험셋이 있으면 τ를 고정한 채
  ROC-AUC · 오답 즉답률 · TPR(95% 오차 범위) · 라벨별 이관율 · 출처별 AUC · 쌍 단위 AUC · 서비스 보조 지표(표 9.5)
점수는 시그모이드 확률(0~1)로 바꿔 τ를 정한다(서빙도 같은 확률을 τ와 비교한다).
torch 부분은 modules.inference.torch_scorer에 있고, 이 파일은 torch 없이 import된다.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from modules.evaluate.stats import auc_with_ci, r6, wilson
from modules.train.metrics import roc_auc
from modules.train.pairs import read_jsonl

VALIDATION_FILE = "validation.jsonl"
TEST_FILE = "test.jsonl"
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




# ---- 평가 행 · 채점 ---------------------------------------------------------------


@dataclass
class EvalRow:
    """검증 · 시험셋 한 줄(질문 1 : 후보 최대 20). 리포트 파일에는 번호 · 라벨만 남기고 원문은 남기지 않는다."""

    question_id: str
    question: str
    label: str
    source: str
    gold_in_candidates: bool
    gold_ids: list
    candidate_ids: list
    evidences: list

    @property
    def target(self) -> int:
        return 1 if self.label == "ANSWERABLE" else 0

    @property
    def in_question_eval(self) -> bool:
        """판정 모델 평가(QUESTION)에 쓰는 행: 이관 대상 + 정답 근거가 후보에 든 답변 가능 질문(4.1)."""
        return bool(self.evidences) and (self.target == 0 or self.gold_in_candidates)


def load_rows(path: Path) -> list:
    rows = []
    for index, row in enumerate(read_jsonl(path)):
        candidates = row.get("candidates") or []
        rows.append(EvalRow(
            question_id=str(row.get("eval_question_id") or f"row-{index + 1}"),
            question=row["question_text"],
            label=row["label"],
            source=str(row.get("question_source") or "UNKNOWN"),
            gold_in_candidates=bool(row.get("gold_in_candidates")),
            gold_ids=[str(g) for g in row.get("gold_evidence_ids") or []],
            candidate_ids=[str(c.get("evidence_id", k)) for k, c in enumerate(candidates)],
            evidences=[c["evidence_text"] for c in candidates],
        ))
    ids = [r.question_id for r in rows]
    if len(set(ids)) != len(ids):  # 점수 파일 · 리포트가 질문 번호로 이어지므로 겹치면 조용히 틀린다
        raise ValueError(f"{Path(path).name}: duplicate eval_question_id")
    return rows


def best(probs: Sequence[float]) -> float:
    """질문 점수 = 후보 점수 최고값. 후보가 없으면 0(항상 이관)."""
    return max(probs) if probs else 0.0


class _Progress:
    def __init__(self, total: int, report: Callable[..., None], check_cancel: Callable[[], None]):
        self.total = max(total, 1)
        self.done = 0
        self.report = report
        self.check_cancel = check_cancel

    def add(self, n: int) -> None:
        self.done += n
        self.report(progress=min(self.done / self.total, 0.99))
        self.check_cancel()


def candidate_probs(scorer: Scorer, rows: Sequence[EvalRow], progress: _Progress) -> list:
    """행마다 후보별 시그모이드 확률."""
    items = [(r.question, e) for r in rows for e in r.evidences]
    logits: list = []
    for start in range(0, len(items), SCORE_CHUNK):
        chunk = items[start:start + SCORE_CHUNK]
        logits.extend(scorer.score(chunk))
        progress.add(len(chunk))
    out, start = [], 0
    for r in rows:
        out.append([sigmoid(x) for x in logits[start:start + len(r.evidences)]])
        start += len(r.evidences)
    return out


def _pairs(rows: Sequence[EvalRow]) -> int:
    return sum(len(r.evidences) for r in rows)


# ---- 지표 ----------------------------------------------------------------------------


def escalation_by_label(rows: Sequence[EvalRow], scores: Sequence[float], tau: float) -> dict:
    """라벨별 이관율(점수 < τ). 의견 질문 이관율이 여기 OPINION 값이다."""
    out = {}
    for label in sorted({r.label for r in rows}):
        picked = [s for r, s in zip(rows, scores) if r.label == label]
        out[label] = r6(sum(1 for s in picked if s < tau) / len(picked))
    return out


def question_metrics(rows: Sequence[EvalRow], probs: Sequence[Sequence[float]], tau: float) -> dict:
    """시험셋 판정 모델 지표(QUESTION · PAIR, 9.2). τ는 고정, 대상은 in_question_eval 행."""
    picked = [(r, p) for r, p in zip(rows, probs) if r.in_question_eval]
    eval_rows = [r for r, _ in picked]
    labels = [r.target for r in eval_rows]
    scores = [best(p) for _, p in picked]
    positives = sum(labels)
    negatives = len(labels) - positives
    fp = sum(1 for s, y in zip(scores, labels) if y == 0 and s >= tau)
    tp = sum(1 for s, y in zip(scores, labels) if y == 1 and s >= tau)

    by_source = {}
    for source in sorted({r.source for r in eval_rows}):
        idx = [i for i, r in enumerate(eval_rows) if r.source == source]
        src_labels = [labels[i] for i in idx]
        by_source[source] = {
            "roc_auc": r6(roc_auc(src_labels, [scores[i] for i in idx])),
            "answerable_in_candidates": sum(src_labels),
            "escalation_targets": len(src_labels) - sum(src_labels),
        }

    pair_labels, pair_scores = [], []
    for r, p in picked:
        gold = set(r.gold_ids)
        for cid, prob in zip(r.candidate_ids, p):
            pair_labels.append(1 if cid in gold else 0)
            pair_scores.append(prob)

    return {
        "roc_auc": auc_with_ci(labels, scores),
        "false_answer_rate": wilson(fp, negatives),
        "tpr": wilson(tp, positives),
        "eval_counts": {"answerable_in_candidates": positives, "escalation_targets": negatives},
        "escalation_by_label": escalation_by_label(eval_rows, scores, tau),
        "by_question_source": by_source,
        "pair_roc_auc": r6(roc_auc(pair_labels, pair_scores)),
    }


def service_metrics(rows: Sequence[EvalRow], probs: Sequence[Sequence[float]], tau: float) -> dict:
    """시험셋 전체 기준 보조 지표(표 9.5). 목표치 없음, 기록 · 보고용."""
    answerable = [(r, p) for r, p in zip(rows, probs) if r.target == 1]
    found = [(r, p) for r, p in answerable if r.gold_in_candidates and r.evidences]
    missed = [(r, p) for r, p in answerable if not (r.gold_in_candidates and r.evidences)]
    answered = [(r, p) for r, p in found if best(p) >= tau]
    hits = sum(1 for r, p in answered if r.candidate_ids[p.index(best(p))] in set(r.gold_ids))

    def ratio(k: int, n: int) -> Optional[float]:
        return r6(k / n) if n else None

    return {
        "retrieval_success_rate": ratio(len(found), len(answerable)),
        "retrieval_fail_answer_rate": ratio(sum(1 for _, p in missed if best(p) >= tau), len(missed)),
        "evidence_hit_rate": ratio(hits, len(answered)),
        "counts": {"answerable": len(answerable), "retrieval_missed": len(missed),
                   "answered_with_gold": len(answered)},
    }


def question_records(rows: Sequence[EvalRow], probs: Sequence[Sequence[float]]) -> list:
    """리포트 파일용 질문별 최고 점수(번호 · 라벨만, 원문 없음)."""
    out = []
    for r, p in zip(rows, probs):
        top = r.candidate_ids[p.index(best(p))] if p else None
        out.append({"eval_question_id": r.question_id, "label": r.label, "question_source": r.source,
                    "in_question_eval": r.in_question_eval, "gold_in_candidates": r.gold_in_candidates,
                    "score": best(p), "top_evidence_id": top})
    return out


# ---- 평가 실행 ----------------------------------------------------------------------


@dataclass
class EvalResult:
    report: dict     # 7.4.13 응답 칸(threshold · roc_points 포함)
    questions: dict  # 분할별 질문 기록(리포트 파일용)


def evaluate(
    fp16_dir: Path,
    fp32_dir: Path,
    dataset_dir: Path,
    max_fpr: float = 0.04,
    *,
    factory: Optional[ScorerFactory] = None,
    report: Optional[Callable[..., None]] = None,
    check_cancel: Optional[Callable[[], None]] = None,
    baselines: Optional["BaselineRequest"] = None,
) -> EvalResult:
    """6.4.8 1~3: 검증셋으로 fp16 하락 확인 · τ 선정, 시험셋이 있으면 τ를 고정한 채 시험셋 지표를 잰다.

    시험셋 결과를 보고 τ를 고치지 않는다. 시험셋이 없으면 검증셋 결과만 내고 시험셋 칸은 비운다.
    baselines를 주면 같은 검증 · 시험셋으로 베이스라인(6.4.8 5)도 잰다(modules.evaluate.baselines).
    """
    report = report or (lambda **_: None)
    check_cancel = check_cancel or (lambda: None)
    factory = factory or _default_factory()
    dataset_dir = Path(dataset_dir)
    valid_rows = [r for r in load_rows(dataset_dir / VALIDATION_FILE) if r.in_question_eval]
    labels = [r.target for r in valid_rows]
    if len(set(labels)) < 2:
        raise ValueError("validation set needs both answerable and escalation questions")
    test_path = dataset_dir / TEST_FILE
    test_rows = load_rows(test_path) if test_path.exists() else None
    if test_rows is None:
        baselines = None  # 베이스라인은 시험셋으로 잰다
    file_scores = {}
    if baselines is not None and baselines.score_file is not None:  # GPU를 쓰기 전에 파일부터 확인한다
        from modules.evaluate.baselines import read_score_file

        file_scores = read_score_file(baselines.score_file, valid_rows, test_rows or [],
                                      baselines.validation_set_version, baselines.test_set_version)
    pretrained = baselines is not None and baselines.pretrained_dir is not None
    extra = _pairs(valid_rows) + _pairs(test_rows or []) if pretrained else 0
    progress = _Progress(2 * _pairs(valid_rows) + _pairs(test_rows or []) + extra, report, check_cancel)

    check_cancel()
    scorer = factory.open(Path(fp32_dir), "fp32")
    try:
        valid32 = candidate_probs(scorer, valid_rows, progress)
    finally:
        scorer.close()
    check_cancel()
    scorer = factory.open(Path(fp16_dir), "fp16")
    try:
        valid16 = candidate_probs(scorer, valid_rows, progress)
        test16 = candidate_probs(scorer, test_rows, progress) if test_rows is not None else None
    finally:
        scorer.close()

    scores16 = [best(p) for p in valid16]
    auc32 = roc_auc(labels, [best(p) for p in valid32])
    auc16 = roc_auc(labels, scores16)
    tau = select_threshold(scores16, labels, max_fpr)
    fpr, tpr = rates_at(scores16, labels, tau)
    drop = auc32 - auc16
    out: dict = {
        "valid_auc_fp32": round(auc32, 6),
        "valid_auc_fp16": round(auc16, 6),
        "precision_auc_drop": round(drop, 6),
        "precision_ok": drop <= MAX_DROP,
        "threshold": tau,
        "max_fpr": max_fpr,
        "valid_false_answer_rate": round(fpr, 6),
        "valid_tpr": round(tpr, 6),
        "valid_eval_counts": {"answerable_in_candidates": sum(labels),
                              "escalation_targets": len(labels) - sum(labels)},
        "valid_escalation_by_label": escalation_by_label(valid_rows, scores16, tau),
        "valid_roc_points": roc_points(scores16, labels),
    }
    questions = {"validation": question_records(valid_rows, valid16)}
    if test_rows is None or test16 is None:
        out["eval_counts"] = out["valid_eval_counts"]  # 검증셋만 평가할 때는 예전처럼 검증셋 값
        out["roc_points"] = out["valid_roc_points"]
        return EvalResult(out, questions)

    out.update(question_metrics(test_rows, test16, tau))
    test_eval = [(r, best(p)) for r, p in zip(test_rows, test16) if r.in_question_eval]
    out["roc_points"] = roc_points([s for _, s in test_eval], [r.target for r, _ in test_eval])
    out["service_metrics"] = service_metrics(test_rows, test16, tau)
    questions["test"] = question_records(test_rows, test16)
    if baselines is None:
        return EvalResult(out, questions)

    from modules.evaluate.baselines import EVALUATORS, SplitScores, baseline_result

    computed = dict(file_scores)
    if pretrained:
        check_cancel()
        scorer = factory.open(Path(baselines.pretrained_dir), "fp16")
        try:
            pre_valid = candidate_probs(scorer, valid_rows, progress)
            pre_test = candidate_probs(scorer, test_rows, progress)
        finally:
            scorer.close()
        computed["PRETRAINED"] = (
            {"base_model": baselines.base_model},
            SplitScores([best(p) for p in pre_valid], pre_valid),
            SplitScores([best(p) for p in pre_test], pre_test),
        )
    out["baselines"] = []
    for name in EVALUATORS:
        if name in computed:
            config, valid, test = computed[name]
            out["baselines"].append(baseline_result(name, config, valid_rows, valid, test_rows, test, max_fpr))
    return EvalResult(out, questions)


@dataclass
class BaselineRequest:
    """이번 평가에서 새로 잴 베이스라인. 재사용하는 베이스라인은 API가 따로 붙인다."""

    pretrained_dir: Optional[Path] = None  # ② 파인튜닝 전 모델(없으면 ②를 재지 않는다)
    base_model: str = ""
    score_file: Optional[dict] = None      # ①③ 로컬 점수 파일 내용(design-changes 18번)
    validation_set_version: Optional[str] = None
    test_set_version: Optional[str] = None


def evaluate_validation(fp16_dir: Path, fp32_dir: Path, dataset_dir: Path, max_fpr: float = 0.04,
                        **kwargs: Any) -> dict:
    """evaluate의 리포트만(예전 이름 유지)."""
    return evaluate(fp16_dir, fp32_dir, dataset_dir, max_fpr, **kwargs).report
