"""LLM_ONLY 판정 프롬프트 (설계서 4장 · 9.2 베이스라인 ③, F4-3).

서비스의 LLM_ONLY 판정(판정 모델 장애 · 800 ms 초과 · 관리자 고정)과 학습서버의 베이스라인 ③(SONNET_ONLY)이
같은 프롬프트 · 같은 방식을 써야 베이스라인 ③ 결과가 곧 장애 때 서비스의 판정 성능이 된다(ch04, ch09).
그래서 프롬프트 원본을 이 패키지 한 곳에 두고, 서빙 설정의 llm_prompt_version으로 골라 쓴다.

규칙: 한 번 쓴 버전의 문구 · 형식은 바꾸지 않는다. 바꾸려면 새 버전(llm-only-v2 …)을 추가하고
베이스라인 ③을 다시 재서 τ_LLM을 갱신한다(9.2).
"""

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

MAX_EVIDENCE = 5  # 답변에 쓰는 근거 수 최대 5 (ch04 4.3)


@dataclass(frozen=True)
class LlmOnlyPrompt:
    version: str
    system: str

    def build(self, question: str, evidences: Sequence[tuple[str, str]]) -> str:
        """질문 + 근거 목록[(evidence_type, text)] → 사용자 메시지. 근거 번호는 1부터."""
        lines = [f"[{i + 1}] ({etype}) {text}" for i, (etype, text) in enumerate(evidences)]
        return "Question: " + question + "\n\nEvidence:\n" + "\n".join(lines)

    def parse(self, reply: str, evidence_count: int, top_k: int = MAX_EVIDENCE) -> tuple[float, list[int]]:
        """모델 응답 → (점수 0~100, 고른 근거의 0부터 시작하는 위치 최대 top_k개, 중복 · 범위 밖 제거).
        JSON을 찾을 수 없거나 형식이 다르면 ValueError."""
        match = re.search(r"\{.*\}", reply, re.S)
        if match is None:
            raise ValueError("no JSON object in reply")
        try:
            parsed = json.loads(match.group(0))
            score = float(parsed["score"])
            numbers = [int(n) for n in parsed.get("evidence") or []]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"malformed reply: {type(exc).__name__}") from None
        if not math.isfinite(score) or not 0 <= score <= 100:
            raise ValueError("score out of range 0..100")
        picked = [n - 1 for n in numbers if 1 <= n <= evidence_count]
        return score, list(dict.fromkeys(picked))[:top_k]


LLM_ONLY_V1 = LlmOnlyPrompt(
    version="llm-only-v1",
    # 백엔드 worker(qa.py JUDGE_SYSTEM, 2026-11-27)에서 그대로 옮겼다. 문구를 고치지 말 것(위 규칙).
    system=(
        "You judge whether lecture evidence answers a student question. Reply with JSON only: "
        '{"score": <integer 0-100, confidence that the numbered evidence answers the question>, '
        '"evidence": [<up to 5 evidence numbers that support the answer, best first>]}. '
        "Opinion questions and questions the evidence does not cover get a low score."
    ),
)

LLM_ONLY_PROMPTS: dict[str, LlmOnlyPrompt] = {p.version: p for p in (LLM_ONLY_V1,)}
DEFAULT_LLM_ONLY_VERSION = LLM_ONLY_V1.version


def get_llm_only_prompt(version: str) -> LlmOnlyPrompt:
    """서빙 설정의 llm_prompt_version → 프롬프트. 없는 버전이면 KeyError(조용히 다른 버전을 쓰지 않는다)."""
    try:
        return LLM_ONLY_PROMPTS[version]
    except KeyError:
        raise KeyError(f"unknown LLM_ONLY prompt version: {version}") from None
