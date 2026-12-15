import pytest

from retrieval.prompts import (
    DEFAULT_LLM_ONLY_VERSION,
    LLM_ONLY_V1,
    get_llm_only_prompt,
)


def test_v1_text_is_frozen():
    # 백엔드 worker가 써 온 문구와 같아야 한다. 바꾸려면 llm-only-v2를 새로 만든다.
    assert DEFAULT_LLM_ONLY_VERSION == "llm-only-v1"
    assert LLM_ONLY_V1.system == (
        "You judge whether lecture evidence answers a student question. Reply with JSON only: "
        '{"score": <integer 0-100, confidence that the numbered evidence answers the question>, '
        '"evidence": [<up to 5 evidence numbers that support the answer, best first>]}. '
        "Opinion questions and questions the evidence does not cover get a low score."
    )


def test_build_numbers_evidence_from_one():
    text = LLM_ONLY_V1.build("What is a heap?", [("DOCUMENT", "A heap is a tree."), ("TRANSCRIPT", "heaps")])
    assert text == "Question: What is a heap?\n\nEvidence:\n[1] (DOCUMENT) A heap is a tree.\n[2] (TRANSCRIPT) heaps"


def test_parse_picks_valid_unique_positions():
    reply = 'Sure.\n{"score": 82, "evidence": [3, 1, 3, 9, 0, 2, 4, 5]}'
    score, picked = LLM_ONLY_V1.parse(reply, evidence_count=6)
    assert score == 82.0
    assert picked == [2, 0, 1, 3, 4]  # 중복 · 범위 밖 제거, 최대 5개, 0부터


def test_parse_without_evidence_is_empty_list():
    assert LLM_ONLY_V1.parse('{"score": 10}', evidence_count=3) == (10.0, [])


@pytest.mark.parametrize("reply", ["no json", '{"evidence": [1]}', '{"score": "high"}',
                                   '{"score": 120}', '{"score": 50, "evidence": ["x"]}'])
def test_parse_rejects_malformed(reply):
    with pytest.raises(ValueError):
        LLM_ONLY_V1.parse(reply, evidence_count=3)


def test_unknown_version_is_key_error():
    assert get_llm_only_prompt("llm-only-v1") is LLM_ONLY_V1
    with pytest.raises(KeyError):
        get_llm_only_prompt("llm-only-v9")


# ---------------------------------------------------------------- 답변 프롬프트 ----

from retrieval.prompts import (  # noqa: E402
    ANSWER_V1,
    ANSWER_V2,
    DEFAULT_ANSWER_VERSION,
    AnswerEvidence,
    get_answer_prompt,
)

SLIDE = AnswerEvidence("DOCUMENT", "교안 p.3", "힙은 완전 이진 트리예요.", before="앞 글", after="뒤 글")
TALK = AnswerEvidence("TRANSCRIPT", "발화 1:05", "힙 정렬은 n log n이에요.")


def test_answer_v1_text_is_frozen():
    # 백엔드 qa.py ANSWER_SYSTEM(2026-12-14 main)과 같아야 한다.
    assert DEFAULT_ANSWER_VERSION == "answer-v3"
    assert ANSWER_V1.system == (
        "You answer a student question during a live lecture using ONLY the numbered evidence. "
        "First line: exactly ANSWER if the evidence is sufficient, otherwise exactly INSUFFICIENT and nothing else. "
        "After ANSWER, on the next line write the answer in Korean in at most 4 sentences, "
        "citing evidence numbers like [1]. "
        "Do not cite numbers that are not listed. Do not add facts that are not in the evidence."
    )


def test_answer_v1_build_matches_backend_format():
    # qa.py generate_answer가 만들던 사용자 메시지와 글자 하나까지 같다.
    assert ANSWER_V1.build("힙이 뭐예요?", [SLIDE, TALK]) == (
        "Question: 힙이 뭐예요?\n\nEvidence:\n"
        "[1] (교안 p.3)\n(앞 문맥) 앞 글\n힙은 완전 이진 트리예요.\n(뒤 문맥) 뒤 글\n\n"
        "[2] (발화 1:05)\n힙 정렬은 n log n이에요."
    )


def test_answer_v2_build_tags_body_and_context():
    assert ANSWER_V2.build("힙이 뭐예요?", [SLIDE, TALK]) == (
        "Question: 힙이 뭐예요?\n\nEvidence:\n"
        "[1] SLIDE 교안 p.3\n<before>앞 글</before>\n"
        "<evidence>힙은 완전 이진 트리예요.</evidence>\n<after>뒤 글</after>\n\n"
        "[2] TRANSCRIPT 발화 1:05\n<evidence>힙 정렬은 n log n이에요.</evidence>"
    )


def test_answer_v2_keeps_backend_contract():
    # 스트리밍 파서 · 인용 검사가 의존하는 형식: 첫 줄 판정 단어, 한국어, [n] 인용.
    for word in ("ANSWER", "INSUFFICIENT", "Korean", "[1]"):
        assert word in ANSWER_V2.system


def test_unknown_answer_version_is_key_error():
    assert get_answer_prompt("answer-v2") is ANSWER_V2
    with pytest.raises(KeyError):
        get_answer_prompt("answer-v9")


def test_expand_with_neighbors_orders_and_dedupes():
    from retrieval.prompts import expand_with_neighbors

    order = ["a", "b", "c", "d", "e", "f"]

    def prev_of(c):
        i = order.index(c)
        return order[i - 1] if i > 0 else None

    def next_of(c):
        i = order.index(c)
        return order[i + 1] if i + 1 < len(order) else None

    # c · d · a를 고름 → b(끝) c d e(앞) a b(앞). b는 c 앞 끝부분 · a 뒤 앞부분 둘 다 필요
    assert expand_with_neighbors(["c", "d", "a"], prev_of, next_of) == [
        ("b", "end"), ("c", ""), ("d", ""), ("e", "start"), ("a", ""), ("b", "start")]
    assert expand_with_neighbors(["c", "c"], prev_of, next_of) == [("b", "end"), ("c", ""), ("d", "start")]


def test_answer_v3_marks_parts():
    from retrieval.prompts import ANSWER_V3

    items = [AnswerEvidence("TRANSCRIPT", "발화 0:50", "앞 조각 끝", part="end"),
             AnswerEvidence("DOCUMENT", "교안 p.3", "힙은 트리예요.")]
    assert ANSWER_V3.build("힙?", items) == (
        "Question: 힙?\n\nEvidence:\n[1] TRANSCRIPT 발화 0:50 (end part)\n<evidence>앞 조각 끝</evidence>\n\n"
        "[2] SLIDE 교안 p.3\n<evidence>힙은 트리예요.</evidence>")
    assert get_answer_prompt("answer-v3") is ANSWER_V3


def test_answer_v4_marks_on_screen_items_and_adds_one_reading_rule():
    from retrieval.prompts import ANSWER_V3, ANSWER_V4

    items = [AnswerEvidence("DOCUMENT", "교안 p.7", "for 반복문", on_screen=True),
             AnswerEvidence("DOCUMENT", "교안 p.3", "힙은 트리예요.")]
    assert ANSWER_V4.build("이 루프는?", items) == (
        "Question: 이 루프는?\n\nEvidence:\n[1] SLIDE 교안 p.7 (shown when asked)\n<evidence>for 반복문</evidence>\n\n"
        "[2] SLIDE 교안 p.3\n<evidence>힙은 트리예요.</evidence>")
    # 표시가 없으면 근거 형식은 v3와 같다
    assert ANSWER_V4.build("힙?", items[1:]) == ANSWER_V3.build("힙?", items[1:])
    assert "(shown when asked)" in ANSWER_V4.system and ANSWER_V4.system.count("\n") == ANSWER_V3.system.count("\n") + 1
    assert get_answer_prompt("answer-v4") is ANSWER_V4
