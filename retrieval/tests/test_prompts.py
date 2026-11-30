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
