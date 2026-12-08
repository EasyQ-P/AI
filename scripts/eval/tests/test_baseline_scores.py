"""베이스라인 ①③ 점수 파일 스크립트 시험. 외부 API 없이(가짜 임베딩 · 가짜 응답) 형식만 확인한다."""

import json

import pytest
from baseline_scores import (
    FORMAT,
    LLM_MAX_TOKENS,
    collect_section,
    load_splits,
    merge_section,
    similarity_section,
    sonnet_requests,
    sonnet_score,
)


def row(qid, texts, label="ANSWERABLE", source="MIT_OCW", ranks=None):
    cands = [{"evidence_id": f"{qid}-c{k}", "evidence_type": "SLIDE", "evidence_text": t,
              **({"rank": ranks[k]} if ranks else {})} for k, t in enumerate(texts)]
    return {"eval_question_id": qid, "question_text": f"q {qid}", "label": label, "source": source,
            "candidates": cands}


def write(dataset, validation, test):
    dataset.mkdir()
    for name, rows in (("validation.jsonl", validation), ("test.jsonl", test)):
        (dataset / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def fake_embed(texts, task):
    """질문은 [1, 0], 'match'가 든 근거는 [1, 0], 나머지는 [0, 1]."""
    if task == "query":
        return [[1.0, 0.0] for _ in texts]
    return [[1.0, 0.0] if "match" in t else [0.0, 1.0] for t in texts]


def test_similarity_scores_per_candidate(tmp_path):
    write(tmp_path / "ds", [row("v1", ["match a", "b"])], [row("t1", ["c", "match d"]), row("t2", [])])
    section = similarity_section(load_splits(tmp_path / "ds"), fake_embed)
    assert section["validation"] == {"v1": {"v1-c0": 1.0, "v1-c1": 0.0}}
    assert section["test"] == {"t1": {"t1-c0": 0.0, "t1-c1": 1.0}, "t2": {}}


def test_aihub_rows_stop_before_any_call(tmp_path):
    write(tmp_path / "ds", [row("v1", ["a"], source="AIHUB")], [row("t1", ["b"])])
    with pytest.raises(SystemExit):
        load_splits(tmp_path / "ds")


def test_sonnet_requests_match_service_call(tmp_path):
    write(tmp_path / "ds", [row("v1", ["second", "first"], ranks=[2, 1])], [row("t1", ["x"]), row("t2", [])])
    requests, index = sonnet_requests(load_splits(tmp_path / "ds"), "claude-sonnet-5-5")
    assert [r["custom_id"] for r in requests] == ["v00000", "t00000"]  # 후보 없는 t2는 보내지 않는다
    params = requests[0]["params"]
    assert params["max_tokens"] == LLM_MAX_TOKENS and params["output_config"] == {"effort": "low"}
    content = params["messages"][0]["content"]
    assert content.index("[1] (SLIDE) first") < content.index("[2] (SLIDE) second")  # rank 순서
    assert index == {"v00000": ["validation", "v1", 2], "t00000": ["test", "t1", 1]}


@pytest.mark.parametrize(("text", "stop", "expected"), [
    ('{"score": 72, "evidence": [2]}', "end_turn", 72.0),
    ('{"score": 72, "evidence": []}', "end_turn", None),   # 고른 근거 없음 → 서비스는 이관
    ('{"score": 72, "evidence": [9]}', "end_turn", None),  # 범위 밖 근거만
    ("not json", "end_turn", None),
    ('{"score": 72, "evidence": [1]}', "refusal", None),
    (None, "errored", None),
])
def test_sonnet_score_follows_service(text, stop, expected):
    assert sonnet_score(text, stop, 3) == expected


def test_collect_and_merge(tmp_path):
    index = {"v00000": ["validation", "v1", 2], "t00000": ["test", "t1", 1], "t00001": ["test", "t2", 1]}
    results = {"v00000": ('{"score": 90, "evidence": [1]}', "end_turn"), "t00000": ("oops", "end_turn")}
    section, counts = collect_section(results, index)
    assert section == {"validation": {"v1": 90.0}, "test": {"t1": None, "t2": None}}
    assert counts == {"scored": 1, "escalated": 1, "missing": 1}

    out = tmp_path / "scores.json"
    merge_section(out, "val-v1", "test-v1", "SONNET_ONLY", section)
    merge_section(out, "val-v1", "test-v1", "SIMILARITY", {"validation": {}, "test": {}})
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["format"] == FORMAT and set(data) >= {"SONNET_ONLY", "SIMILARITY"}
    with pytest.raises(SystemExit):
        merge_section(out, "val-v2", "test-v1", "SIMILARITY", {})
