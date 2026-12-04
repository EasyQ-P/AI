import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_build as tb  # noqa: E402


def test_search_finds_chunk_and_excludes_own():
    corpus = {"L1": {
        "c1": ("발화 1", "캐시 미스를 줄이려면 행렬을 블록으로 나눠 곱한다"),
        "c2": ("발화 2", "병렬 for 루프는 작업을 여러 코어에 나눈다"),
        "c3": ("교안 3쪽", "블록 크기는 캐시 크기에 맞춘다"),
    }}
    s = tb.LectureSearch(corpus)
    assert s.search("L1", "블록 크기는 어떻게 정해요?")[0] == "c3"
    assert "c3" not in s.search("L1", "블록 크기는 어떻게 정해요?", exclude="c3")
    assert s.search("L1", "전혀 관계없는 날씨") == []


def test_cohen_kappa():
    assert tb.cohen_kappa(["A", "B", "A", "B"], ["A", "B", "A", "B"]) == 1.0
    assert tb.cohen_kappa([], []) is None
    k = tb.cohen_kappa(["A", "A", "B", "B"], ["A", "B", "A", "B"])
    assert abs(k) < 1e-9


def test_blind_sample_keeps_ratio_and_size():
    items = [{"lecture_id": f"L{i % 2}", "label": "ANSWERABLE" if i % 3 == 0 else "INSUFFICIENT_EVIDENCE",
              "pair_id": str(i)} for i in range(100)]
    got = tb.blind_sample(items, 10, seed=1)
    assert len(got) == 10 and len({no for no, _ in got}) == 10
    assert all(items[no - 1] is r for no, r in got)
    assert tb.blind_sample(items, 10, seed=1) == got


def test_merge_labels_and_criteria():
    key = [{"no": 1, "pair_id": "p1", "ai_label": "ANSWERABLE"},
           {"no": 2, "pair_id": "p2", "ai_label": "INSUFFICIENT_EVIDENCE"},
           {"no": 3, "pair_id": "p3", "ai_label": "INSUFFICIENT_EVIDENCE"}]
    main = {1: ("ANSWERABLE", ""), 2: ("ANSWERABLE", "검색 1번에 답"), 3: ("EXCLUDE", "깨짐")}
    rows, meta = tb.merge_labels(key, main, [{"no": 1, "main_no": 2}], {1: ("INSUFFICIENT_EVIDENCE", "")})
    assert [r["label"] for r in rows] == ["ANSWERABLE", "ANSWERABLE", "EXCLUDE"]
    assert rows[1]["label_reviewer2"] == "INSUFFICIENT_EVIDENCE" and rows[0]["label_reviewer2"] is None
    assert meta["second_reviewed"] == 1 and meta["human_disagree"] == [2]
    with pytest.raises(ValueError):
        tb.merge_labels(key, {1: ("ANSWERABLE", "")}, [], {})
    c = tb.criteria(tb.collections.Counter({"ANSWERABLE": 170, "INSUFFICIENT_EVIDENCE": 330, "OPINION": 100,
                                            "EXCLUDE": 5}))
    assert c["questions"] == 600 and c["escalate"] == 430 and all(c["ok"].values())


def test_opinion_rows():
    rows = [{"no": 1, "lecture_id": "6.172_F18_L02", "course_id": "6.172_F18", "evidence_id": "e1"},
            {"no": 2, "lecture_id": "6.172_F18_L02", "course_id": "6.172_F18", "evidence_id": "e2"}]
    out, meta = tb.opinion_rows(rows, {1: ("교수님은 이 방법을 실제로 많이 쓰세요?", "ai-1", ""), 2: ("", "", "")})
    assert len(out) == 1 and out[0]["label"] == "OPINION" and out[0]["question_source"] == "HUMAN"
    assert meta["blank"] == 1
    with pytest.raises(ValueError):
        tb.opinion_rows(rows, {1: ("같은 질문이에요 교수님?", "", ""), 2: ("같은 질문이에요 교수님?", "", "")})


def test_parse_ai_answers():
    text = "1,ANSWERABLE\n[2] INSUFFICIENT_EVIDENCE\n3: OPINION\n설명 줄\n4,MAYBE\n"
    assert tb.parse_ai_answers(text) == {1: "ANSWERABLE", 2: "INSUFFICIENT_EVIDENCE", 3: "OPINION"}


def test_apply_final():
    rows = [{"no": 1, "label": "OPINION", "label_reviewer1": "OPINION"},
            {"no": 2, "label": "ANSWERABLE", "label_reviewer1": "ANSWERABLE"}]
    out, changed = tb.apply_final(rows, {1: "INSUFFICIENT_EVIDENCE", 2: "ANSWERABLE"}, "기준 적용")
    assert changed == 1
    assert out[0]["label"] == out[0]["label_reviewer1"] == "INSUFFICIENT_EVIDENCE"
    assert out[0]["label_before"] == "OPINION" and "label_before" not in out[1]
    with pytest.raises(ValueError):
        tb.apply_final(rows, {9: "OPINION"}, "x")


def test_nogold_final():
    rows = [{"no": 1, "pair_id": "a", "label": "ANSWERABLE"}, {"no": 2, "pair_id": "b", "label": "ANSWERABLE"},
            {"no": 3, "pair_id": "c", "label": "INSUFFICIENT_EVIDENCE"}]
    gold = [{"pair_id": "a", "gold_evidence_ids": []}, {"pair_id": "b", "gold_evidence_ids": ["x"]},
            {"pair_id": "c", "gold_evidence_ids": []}]
    assert tb.nogold_final(rows, gold) == {1: "INSUFFICIENT_EVIDENCE"}
    with pytest.raises(ValueError):
        tb.nogold_final(rows, [{"pair_id": "z", "gold_evidence_ids": []}])


def test_premark():
    assert tb.premark({"synth_label": "ANSWERABLE", "memo": ""}, 3) == ({"근거"}, "")
    marks, hint = tb.premark({"synth_label": "INSUFFICIENT_EVIDENCE", "memo": "같은 강의 검색 2"}, 3)
    assert marks == {"검색2"} and hint
    marks, hint = tb.premark({"synth_label": "INSUFFICIENT_EVIDENCE", "memo": "검색 9"}, 3)
    assert marks == {"근거"} and hint


def test_gold_rows_and_read():
    corpus = {"L1": {"e1": ("발화 0001", "가"), "e2": ("발화 0002", "나"), "s5": ("교안 5쪽", "다")}}
    labels = [{"no": 1, "pair_id": "p1", "label": "ANSWERABLE", "synth_label": "ANSWERABLE", "memo": ""},
              {"no": 2, "pair_id": "p2", "label": "INSUFFICIENT_EVIDENCE", "synth_label": "ANSWERABLE", "memo": ""}]
    key = {1: {"search_hits": ["e2"]}, 2: {"search_hits": []}}
    sel = {"p1": {"lecture_id": "L1", "evidence_id": "e1", "evidence_type": "TRANSCRIPT", "evidence_text": "가",
                  "question_text": "질문"}}
    rows = tb.gold_rows(labels, key, sel, corpus)
    assert [r["slot"] for r in rows] == ["근거", "검색1", tb.OTHER_SLOT] and rows[0]["mark"] == "O"
    keys = [{k: r[k] for k in ("no", "pair_id", "lecture_id", "slot", "evidence_id")} for r in rows]
    h = {c: i for i, c in enumerate(tb.GOLD_HDR)}

    def row(r, mark=None, name=None, memo=None):
        v = [None] * len(tb.GOLD_HDR)
        v[h["번호"]], v[h["자리"]], v[h["정답"]], v[h["조각 이름"]], v[h["메모"]] = r["no"], r["slot"], mark, name, memo
        return tuple(v)

    vals = [row(rows[0]), row(rows[1], "O"), row(rows[2], name="교안 5쪽, 발화0002", memo="여러 곳")]
    out, meta = tb.read_gold(vals, keys, corpus)
    assert out[0]["gold_evidence_ids"] == ["e2", "s5"] and meta["with_memo"] == [1]
    with pytest.raises(ValueError):
        tb.read_gold([row(rows[0]), row(rows[1]), row(rows[2], name="교안 9쪽")], keys, corpus)
    with pytest.raises(ValueError):
        tb.read_gold(vals[:2], keys, corpus)
    two = {"a_1": ("교안 4쪽", "x"), "a_2": ("교안 4쪽", "y"), "b": ("발화 0001", "z")}
    assert tb.display_names(two) == {"a_1": "교안 4쪽-1", "a_2": "교안 4쪽-2", "b": "발화 0001"}
