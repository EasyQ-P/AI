"""LLM_ONLY 판정 프롬프트 (설계서 4장 · 9.2 베이스라인 ③, F4-3)와 답변 생성 프롬프트 (6.1.4).

서비스의 LLM_ONLY 판정(판정 모델 장애 · 800 ms 초과 · 관리자 고정)과 학습서버의 베이스라인 ③(SONNET_ONLY)이
같은 프롬프트 · 같은 방식을 써야 베이스라인 ③ 결과가 곧 장애 때 서비스의 판정 성능이 된다(ch04, ch09).
그래서 프롬프트 원본을 이 패키지 한 곳에 두고, 서빙 설정의 llm_prompt_version으로 골라 쓴다.

규칙: 한 번 쓴 버전의 문구 · 형식은 바꾸지 않는다. 바꾸려면 새 버전(llm-only-v2 …)을 추가하고
베이스라인 ③을 다시 재서 τ_LLM을 갱신한다(9.2).

답변 프롬프트도 같은 규칙: 서비스 worker(qa.py)와 근거 충실도 측정 스크립트가 같은 글 · 같은 입력 형식을 쓴다.
버전을 바꾸면 9.1 2) 근거 충실도를 다시 잰다.
"""

import json
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Optional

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


# ---------------------------------------------------------------- 답변 생성 (6.1.4) ----

ANSWER_FIRST_LINES = ("ANSWER", "INSUFFICIENT")  # 첫 줄 판정 단어. 백엔드 스트리밍 파서가 의존한다.


@dataclass(frozen=True)
class AnswerEvidence:
    """답변에 넘기는 근거 하나. before · after는 같은 문서(또는 발화 흐름) 앞뒤 조각에서 자른 문맥(없으면 "")."""

    source_type: str  # DOCUMENT | TRANSCRIPT
    label: str  # 위치 표시: "교안 p.3" · "발화 12:34" (백엔드 location_label)
    content: str
    before: str = ""
    after: str = ""
    part: str = ""  # answer-v3: "" 조각 전체 · "end" 앞 조각의 끝부분 · "start" 뒤 조각의 앞부분
    on_screen: bool = False  # answer-v4: 질문할 때 화면의 슬라이드 · 직전 발화(설계 변경 27)


def _evidence_v1(i: int, e: AnswerEvidence) -> str:
    return (f"[{i}] ({e.label})\n" + (f"(앞 문맥) {e.before}\n" if e.before else "") + e.content
            + (f"\n(뒤 문맥) {e.after}" if e.after else ""))


def _evidence_v2(i: int, e: AnswerEvidence) -> str:
    kind = "SLIDE" if e.source_type == "DOCUMENT" else "TRANSCRIPT"
    return (f"[{i}] {kind} {e.label}\n" + (f"<before>{e.before}</before>\n" if e.before else "")
            + f"<evidence>{e.content}</evidence>" + (f"\n<after>{e.after}</after>" if e.after else ""))


_PART_NOTES = {"": "", "end": " (end part)", "start": " (start part)"}


def _evidence_v3(i: int, e: AnswerEvidence) -> str:
    kind = "SLIDE" if e.source_type == "DOCUMENT" else "TRANSCRIPT"
    return f"[{i}] {kind} {e.label}{_PART_NOTES[e.part]}\n<evidence>{e.content}</evidence>"


def _evidence_v4(i: int, e: AnswerEvidence) -> str:
    kind = "SLIDE" if e.source_type == "DOCUMENT" else "TRANSCRIPT"
    mark = " (shown when asked)" if e.on_screen else ""
    return f"[{i}] {kind} {e.label}{_PART_NOTES[e.part]}{mark}\n<evidence>{e.content}</evidence>"


_EVIDENCE_FORMATS = {"v1": _evidence_v1, "v2": _evidence_v2, "v3": _evidence_v3, "v4": _evidence_v4}


def expand_with_neighbors(selected: Sequence[str], prev_of: Callable[[str], Optional[str]],
                          next_of: Callable[[str], Optional[str]]) -> list[tuple[str, str]]:
    """answer-v3 근거 목록: 고른 조각마다 앞 조각(끝부분) · 조각 · 뒤 조각(앞부분)을 읽는 순서로 → [(조각 ID, part)].
    part: "" 조각 전체 · "end" 앞 조각의 끝 CONTEXT_CHARS자 · "start" 뒤 조각의 앞 CONTEXT_CHARS자.
    같은 (조각, part)는 한 번만 넣는다. 고른 조각 A · C 사이의 B는 A 뒤("start")와 C 앞("end") 둘 다 들어가
    v1 · v2가 받는 앞뒤 문맥과 같아진다. 고른 조각은 앞뒤 조각으로 다시 넣지 않는다(전체로 들어간다)."""
    chosen = set(selected)
    seen: set = set()
    out: list[tuple[str, str]] = []

    def add(cid: str, part: str) -> None:
        if (cid, part) not in seen:
            out.append((cid, part))
            seen.add((cid, part))

    for cid in selected:
        if (cid, "") in seen:
            continue
        prev, nxt = prev_of(cid), next_of(cid)
        if prev and prev not in chosen:
            add(prev, "end")
        add(cid, "")
        if nxt and nxt not in chosen:
            add(nxt, "start")
    return out


CONTEXT_CHARS = 300  # 앞뒤 조각에서 넘기는 글자 수(백엔드 qa.py context와 같음)


@dataclass(frozen=True)
class AnswerPrompt:
    version: str
    system: str
    evidence_format: str  # _EVIDENCE_FORMATS 키

    def build(self, question: str, evidences: Sequence[AnswerEvidence]) -> str:
        """질문 + 근거 목록 → 사용자 메시지. 근거 번호는 1부터(인용 [n]과 같은 번호)."""
        fmt = _EVIDENCE_FORMATS[self.evidence_format]
        return "Question: " + question + "\n\nEvidence:\n" + "\n\n".join(
            fmt(i, e) for i, e in enumerate(evidences, 1))


ANSWER_V1 = AnswerPrompt(
    version="answer-v1",
    # 백엔드 worker(qa.py ANSWER_SYSTEM, 2026-12-14 main)에서 그대로 옮겼다. 문구 · 입력 형식을 고치지 말 것.
    system=(
        "You answer a student question during a live lecture using ONLY the numbered evidence. "
        "First line: exactly ANSWER if the evidence is sufficient, otherwise exactly INSUFFICIENT and nothing else. "
        "After ANSWER, on the next line write the answer in Korean in at most 4 sentences, "
        "citing evidence numbers like [1]. "
        "Do not cite numbers that are not listed. Do not add facts that are not in the evidence."
    ),
    evidence_format="v1",
)

ANSWER_V2 = AnswerPrompt(
    version="answer-v2",
    # 12/14 사용자와 정함(docs/work/prompts-current-1214.md): 사실은 <evidence> 본문에서만 · 충분 기준 ·
    # 문장마다 인용 · 해요체 · STT는 교안 표기만 따름 · 핵심이 빠지면 INSUFFICIENT.
    system=(
        "You answer an audience question during a live lecture, using only the lecture evidence given with it.\n"
        "\n"
        "How to read the evidence\n"
        "- Each numbered item has an <evidence> body, with <before> and <after> context around it.\n"
        "- Take every fact in your answer from <evidence> bodies only. Use <before> and <after> only to understand "
        "what the body is about; never state anything that appears only in them.\n"
        "- TRANSCRIPT items come from speech recognition and may contain misheard words. When a SLIDE item writes "
        "the same term, use the slide's spelling. Do not correct words in any other way. Leave out anything whose "
        "meaning is unclear.\n"
        "\n"
        "Decide\n"
        "- The first line is exactly one word: ANSWER or INSUFFICIENT.\n"
        "- ANSWER: the evidence bodies alone directly answer the core of the question.\n"
        "- INSUFFICIENT: the bodies do not contain the answer; answering would need guessing; the answer is only in "
        "<before> or <after>; only part of the question is covered and the missing part is essential (for example, "
        "a comparison where one side is missing); the question asks for an opinion, evaluation or personal "
        "experience; or it is unrelated to the lecture.\n"
        "- After INSUFFICIENT, write nothing else.\n"
        "\n"
        "Write the answer\n"
        "- From the next line, write 1 to 4 sentences in Korean.\n"
        "- Answer the question directly in the first sentence.\n"
        "- End every sentence with the number of the evidence it comes from, placed before the final period: "
        '"…예요 [1]." or "…예요 [1][3]." for two. Never put the number after the period.\n'
        "- Use a friendly polite tone ending in 요 (해요체), as if the lecturer were explaining briefly. Do not write "
        'phrases like "근거에 따르면", "~라고 설명됩니다" or "자료에서는".\n'
        "- Do not repeat the same point.\n"
        "- Do not mention that something is missing from the evidence.\n"
        "- Cite only listed numbers. Do not add facts or general knowledge that are not in the evidence bodies."
    ),
    evidence_format="v2",
)

ANSWER_V3 = AnswerPrompt(
    version="answer-v3",
    # 12/14: v2(앞뒤 문맥은 읽기만)로도 문맥 내용이 답에 섞여 충실도가 그대로(검증 30개 89.1% → 90.7%).
    # 앞뒤 조각을 번호 붙은 근거로 넘겨 인용할 수 있게 한다(expand_with_neighbors). 나머지 규칙은 v2와 같다.
    system=(
        "You answer an audience question during a live lecture, using only the lecture evidence given with it.\n"
        "\n"
        "How to read the evidence\n"
        "- Each numbered item is a piece of the lecture inside <evidence>. Items marked (end part) or (start part) "
        "are only the end or the start of the piece right before or after another item, so the pieces read in order.\n"
        "- Take every fact in your answer from the items, and cite the item that contains it.\n"
        "- TRANSCRIPT items come from speech recognition and may contain misheard words. When a SLIDE item writes "
        "the same term, use the slide's spelling. Do not correct words in any other way. Leave out anything whose "
        "meaning is unclear.\n"
        "\n"
        "Decide\n"
        "- The first line is exactly one word: ANSWER or INSUFFICIENT.\n"
        "- ANSWER: the items directly answer the core of the question.\n"
        "- INSUFFICIENT: the items do not contain the answer; answering would need guessing; only part of the "
        "question is covered and the missing part is essential (for example, a comparison where one side is "
        "missing); the question asks for an opinion, evaluation or personal experience; or it is unrelated to the "
        "lecture.\n"
        "- After INSUFFICIENT, write nothing else.\n"
        "\n"
        "Write the answer\n"
        "- From the next line, write 1 to 4 sentences in Korean.\n"
        "- Answer the question directly in the first sentence.\n"
        "- End every sentence with the number of the item it comes from, placed before the final period: "
        '"…예요 [1]." or "…예요 [1][3]." for two. Never put the number after the period.\n'
        "- Use a friendly polite tone ending in 요 (해요체), as if the lecturer were explaining briefly. Do not write "
        'phrases like "근거에 따르면", "~라고 설명됩니다" or "자료에서는".\n'
        "- Do not repeat the same point.\n"
        "- Do not mention that something is missing from the evidence.\n"
        "- Cite only listed numbers. Do not add facts or general knowledge that are not in the items."
    ),
    evidence_format="v3",
)

ANSWER_V4 = AnswerPrompt(
    version="answer-v4",
    # 12/15 설계 변경 27: "이 코드" · "이 루프"처럼 대상을 이름 없이 가리키는 질문은 지금 화면의 것을 뜻한다.
    # 백엔드가 질문할 때 화면의 슬라이드 · 직전 발화를 근거에 (shown when asked)로 붙이고,
    # 그 근거를 가리킨다고 읽게 한다.
    # 거절 규칙("흐릿하면 이관")은 근거에 끌려가 효과가 없었다(12/15 측정, 5건 중 0~1건). 표시가 없으면 v3와 같다.
    system=ANSWER_V3.system.replace(
        "Do not correct words in any other way. Leave out anything whose "
        "meaning is unclear.\n",
        "Do not correct words in any other way. Leave out anything whose "
        "meaning is unclear.\n"
        "- Items marked (shown when asked) are the slide on screen and the words spoken just before the question was "
        "asked. When the question points to something without naming it (\"이 코드\", \"이 루프\", \"그 예시\"), it "
        "means the thing in those items.\n",
    ),
    evidence_format="v4",
)
assert ANSWER_V4.system != ANSWER_V3.system

ANSWER_PROMPTS: dict[str, AnswerPrompt] = {p.version: p for p in (ANSWER_V1, ANSWER_V2, ANSWER_V3, ANSWER_V4)}
DEFAULT_ANSWER_VERSION = ANSWER_V3.version  # 서비스 기본(design-changes 23번, 12/15).


def get_answer_prompt(version: str) -> AnswerPrompt:
    """답변 프롬프트 버전 → 프롬프트. 없는 버전이면 KeyError(조용히 다른 버전을 쓰지 않는다)."""
    try:
        return ANSWER_PROMPTS[version]
    except KeyError:
        raise KeyError(f"unknown answer prompt version: {version}") from None
