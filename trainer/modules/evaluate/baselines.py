"""베이스라인 3종(6.4.8 5, 9.2 표 9.15) — 판정 모델과 같은 검증 · 시험셋, 같은 τ 규칙으로 잰다.

- SIMILARITY(①): 질문 · 후보 임베딩 코사인 유사도 최고값. 로컬에서 계산한 점수 파일로 받는다(design-changes 18번).
- PRETRAINED(②): 파인튜닝 전 bge-reranker-v2-m3를 fp16으로 학과 서버 GPU에서 채점한다.
- SONNET_ONLY(③): 서비스 LLM_ONLY와 같은 프롬프트의 0~100 점수. 로컬에서 계산한 점수 파일로 받는다.
  검증셋에서 τ와 같은 규칙으로 τ_LLM을 정하고, 만족하는 점수가 없으면 101(모두 이관)로 둔다.
  서비스가 이관하는 응답(해석 실패 · 거절 · 고른 근거 없음)은 파일에 null로 오고 이관(점수 -1)으로 센다.
점수 파일에는 질문 번호 · 근거 번호와 점수만 있다(원문 없음). 형식은 SCORES_FORMAT.
"""

from collections.abc import Sequence
from typing import Optional

from modules.evaluate import EvalRow, best, rates_at, roc_points, select_threshold
from modules.evaluate.stats import auc_with_ci, r6
from modules.train.metrics import roc_auc

EVALUATORS = ("SIMILARITY", "PRETRAINED", "SONNET_ONLY")
FILE_EVALUATORS = ("SIMILARITY", "SONNET_ONLY")
SCORES_FORMAT = "easyq-baseline-scores-v1"
NO_SCORE = -1.0          # Sonnet 응답 해석 실패 · 후보 없음 → 이관
LLM_ALL_ESCALATE = 101   # τ_LLM을 만족하는 점수가 없을 때(모든 질문 이관)


class SplitScores:
    """한 분할의 질문 점수와(있으면) 후보별 점수. rows와 순서가 같다."""

    def __init__(self, questions: list, candidates: Optional[list] = None):
        self.questions = questions
        self.candidates = candidates


def _split_from_file(evaluator: str, split: str, rows: Sequence[EvalRow], scores: dict) -> SplitScores:
    if not isinstance(scores, dict):
        raise ValueError(f"{evaluator}.{split} must be an object")
    questions, candidates = [], []
    for row in rows:
        value = scores.get(row.question_id)
        if value is None and row.question_id not in scores and row.evidences:
            raise ValueError(f"{evaluator}.{split}: score missing for {row.question_id}")
        if evaluator == "SONNET_ONLY":
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not 0 <= value <= 100):
                raise ValueError(f"SONNET_ONLY.{split}: score must be a number 0-100 or null ({row.question_id})")
            questions.append(float(value) if value is not None and row.evidences else NO_SCORE)
            continue
        per_candidate = value or {}
        if not isinstance(per_candidate, dict):
            raise ValueError(f"SIMILARITY.{split}: {row.question_id} must map evidence_id to score")
        try:
            cand = [float(per_candidate[cid]) for cid in row.candidate_ids]
        except KeyError as exc:
            raise ValueError(f"SIMILARITY.{split}: candidate score missing for {row.question_id}") from exc
        candidates.append(cand)
        questions.append(best(cand))
    return SplitScores(questions, candidates if evaluator == "SIMILARITY" else None)


def read_score_file(data: dict, valid_rows: Sequence[EvalRow], test_rows: Sequence[EvalRow],
                    validation_set_version: Optional[str], test_set_version: Optional[str]) -> dict:
    """로컬 점수 파일 → {평가자: (config, 검증 SplitScores, 시험 SplitScores)}. 버전 · 질문이 맞지 않으면 ValueError."""
    if not isinstance(data, dict) or data.get("format") != SCORES_FORMAT:
        raise ValueError(f"baseline score file format must be {SCORES_FORMAT}")
    for field, expected in (("validation_set_version", validation_set_version), ("test_set_version", test_set_version)):
        if data.get(field) != expected:
            raise ValueError(f"baseline score file {field} {data.get(field)!r} != {expected!r}")
    out = {}
    for evaluator in FILE_EVALUATORS:
        section = data.get(evaluator)
        if section is None:
            continue
        config = section.get("config") or {}
        if evaluator == "SONNET_ONLY" and not (config.get("llm_model_id") and config.get("llm_prompt_version")):
            raise ValueError("SONNET_ONLY.config needs llm_model_id and llm_prompt_version")
        out[evaluator] = (
            config,
            _split_from_file(evaluator, "validation", valid_rows, section.get("validation")),
            _split_from_file(evaluator, "test", test_rows, section.get("test")),
        )
    return out


def baseline_result(evaluator: str, config: dict, valid_rows: Sequence[EvalRow], valid: SplitScores,
                    test_rows: Sequence[EvalRow], test: SplitScores, max_fpr: float) -> dict:
    """검증셋으로 τ(③은 τ_LLM)를 정하고 시험셋에서 τ를 고정한 채 판정 모델과 같은 지표를 잰다."""
    labels = [r.target for r in valid_rows]
    tau = select_threshold(valid.questions, labels, max_fpr)
    if evaluator == "SONNET_ONLY":  # 서비스는 응답 점수(0~100)를 τ_LLM과 그대로 비교한다
        tau = LLM_ALL_ESCALATE if tau > max(valid.questions) else (int(tau) if float(tau).is_integer() else tau)
    valid_fpr, valid_tpr = rates_at(valid.questions, labels, tau)

    picked = [i for i, r in enumerate(test_rows) if r.in_question_eval]
    test_labels = [test_rows[i].target for i in picked]
    test_scores = [test.questions[i] for i in picked]
    fpr, tpr = rates_at(test_scores, test_labels, tau)
    auc = auc_with_ci(test_labels, test_scores)
    out = {
        "evaluator": evaluator,
        "roc_auc": auc["value"],
        "roc_auc_ci": [auc["ci_low"], auc["ci_high"]],
        "false_answer_rate": r6(fpr),
        "tpr": r6(tpr),
        "threshold": tau,
        "max_fpr": max_fpr,
        "valid_auc": r6(roc_auc(labels, valid.questions)),
        "valid_false_answer_rate": r6(valid_fpr),
        "valid_tpr": r6(valid_tpr),
        "config": config,
        "reused": False,
        "roc_points": roc_points(test_scores, test_labels),
    }
    if test.candidates is not None:  # 쌍 단위(③은 질문마다 점수 하나라 계산하지 않는다)
        pair_labels, pair_scores = [], []
        for i in picked:
            gold = set(test_rows[i].gold_ids)
            for cid, score in zip(test_rows[i].candidate_ids, test.candidates[i]):
                pair_labels.append(1 if cid in gold else 0)
                pair_scores.append(score)
        out["pair_roc_auc"] = r6(roc_auc(pair_labels, pair_scores))
    if evaluator == "SONNET_ONLY":
        out["unparsed"] = {"validation": sum(1 for s in valid.questions if s == NO_SCORE),
                           "test": sum(1 for s in test.questions if s == NO_SCORE)}
    return out


def llm_only_from(baselines: Sequence[dict]) -> Optional[dict]:
    """SONNET_ONLY 결과 → 서빙 LLM_ONLY 설정(τ_LLM · 모델 ID · 프롬프트 버전)."""
    for entry in baselines:
        if entry.get("evaluator") == "SONNET_ONLY":
            config = entry.get("config") or {}
            return {"threshold": entry["threshold"], "llm_model_id": config.get("llm_model_id"),
                    "llm_prompt_version": config.get("llm_prompt_version")}
    return None
