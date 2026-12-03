import json

import pytest
import slide_translate as st


def count(text):  # 가짜 토큰 수: 글자 수
    return len(text)


def pair(pid, eid, text, hn=False, src="MIT_OCW", etype="DOCUMENT"):
    return {"pair_id": pid, "evidence_id": eid, "evidence_text": text, "source": src, "evidence_type": etype,
            "lecture_id": "6.006_S20_L01", "course_id": "6.006_S20", "page_no": 1, "label": "ANSWERABLE",
            "is_hard_negative": hn, "evidence_lang": "en", "question_text": "질문"}


TRAIN = [
    pair("train-slides-v1:a:q1", "D1", "hash table lookup is fast and simple"),
    pair("train-slides-v1:a:q1:hn1", "D2", "sorting arrays with merge sort here", hn=True),
    pair("train-slides-v1:b:q2", "D1", "hash table lookup is fast and simple"),
    pair("train-ocw-v3_1:c:q1", "T1", "발화", etype="TRANSCRIPT"),
    pair("squad:1", "squad-1-1", "wiki", src="SQUAD"),
]


def test_make_inputs_distinct_slide_chunks():
    rows = st.make_inputs(TRAIN, count, max_chars=100)
    assert [r["evidence_id"] for r in rows] == ["D1", "D2"]
    assert rows[0]["en_tokens"] == len(TRAIN[0]["evidence_text"]) and rows[0]["max_chars"] == 100
    assert "max_chars" not in st.make_inputs(TRAIN, count)[0]  # 기본은 상한 없음
    bad = TRAIN + [pair("x", "D1", "different text")]
    with pytest.raises(ValueError, match="본문이 다름"):
        st.make_inputs(bad, count)
    with pytest.raises(ValueError, match="이미 한국어"):
        st.make_inputs(TRAIN + [pair("y:ko", "D1:ko", "한국어")], count)


def test_check_translations_flags():
    inputs = st.make_inputs(TRAIN, count)
    merged = {"D1": "해시 테이블 조회는 빠르고 간단함"}
    res = st.check_translations(inputs, merged, count)
    assert not res["ok"] and res["errors"] == ["번역 없음 D2"]

    merged["D2"] = "sorting arrays with merge sort here"  # 영어 그대로
    res = st.check_translations(inputs, merged, count)
    assert "한글 없음(번역 안 됨) D2" in res["errors"]

    merged["D2"] = "가" * (st.MAX_TOKENS + 20)  # 400 초과
    res = st.check_translations(inputs, merged, count)
    assert res["over_400"] == ["D2"] and not res["ok"]
    retry = res["retry"][0]
    assert retry["max_chars"] < len(merged["D2"]) and "prev_ko_text" in retry
    assert {s["evidence_id"] for s in res["length_suspicious"]} == {"D2"}  # 원문보다 너무 김


def test_merge_outputs_later_file_wins():
    inputs = st.make_inputs(TRAIN, count)
    first = [{"evidence_id": "D1", "ko_text": "긴 번역"}, {"evidence_id": "D2", "ko_text": "정렬"}]
    retry = [{"evidence_id": "D1", "ko_text": "짧음"}]
    merged, errors = st.merge_outputs([first, retry], inputs)
    assert merged == {"D1": "짧음", "D2": "정렬"} and errors == []
    _, errors = st.merge_outputs([first + [{"evidence_id": "Z9", "ko_text": "x"}, first[0]]], inputs)
    assert any("모르는 ID Z9" in e for e in errors) and any("중복 D1" in e for e in errors)


def test_ko_pairs_ids_and_fields():
    out = st.ko_pairs(TRAIN, {"D1": "해시 테이블", "D2": "정렬"})
    assert [r["pair_id"] for r in out] == ["train-slides-v1:a:q1:ko", "train-slides-v1:a:q1:hn1:ko",
                                          "train-slides-v1:b:q2:ko"]
    assert out[0]["evidence_id"] == "D1:ko" and out[0]["evidence_lang"] == "ko"
    assert out[0]["label"] == "ANSWERABLE" and out[1]["is_hard_negative"] is True
    assert TRAIN[0]["evidence_text"].startswith("hash")  # 입력은 그대로
    with pytest.raises(ValueError, match="번역 없음"):
        st.ko_pairs(TRAIN, {"D1": "x"})


def test_check_and_build_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "TokenCounter", lambda name=None: type("T", (), {"count": staticmethod(count)})())
    train_path = tmp_path / "train.jsonl"
    st.write_jsonl(train_path, TRAIN)
    batch = tmp_path / "b"
    meta = st.prepare(train_path, batch, part_size=1, max_chars=650, tokenizer="x")
    assert meta["chunks"] == 2 and meta["parts"] == 2 and meta["hard_negative_pairs"] == 1
    with pytest.raises(FileExistsError):
        st.prepare(train_path, batch, 1, 650, "x")

    st.write_jsonl(batch / "output.jsonl", [{"evidence_id": "D1", "ko_text": "가" * 450},
                                            {"evidence_id": "D2", "ko_text": "정렬"}])
    res = st.check(batch, "x")
    assert res["over_400"] == ["D1"] and (batch / "retry.jsonl").exists()
    with pytest.raises(SystemExit):
        st.build(train_path, batch, "x")

    st.write_jsonl(batch / "retry_out1.jsonl", [{"evidence_id": "D1", "ko_text": "해시 테이블 조회"}])
    assert st.check(batch, "x")["ok"] and not (batch / "retry.jsonl").exists()
    built = st.build(train_path, batch, "x")
    assert built["pairs"] == 3 and built["train_rows_after_add"] == len(TRAIN) + 3
    rows = [json.loads(line) for line in open(batch / "ko_pairs.jsonl", encoding="utf-8")]
    assert rows[0]["evidence_text"] == "해시 테이블 조회"


def test_redo_without_cap(tmp_path):
    batch = tmp_path / "b"
    st.write_jsonl(batch / "input.jsonl", st.make_inputs(TRAIN, count, max_chars=650))
    res = st.redo(batch, ["D2", "D1", "D2"], "상한 때문에 줄임")
    rows = st.read_jsonl(batch / "redo.jsonl")
    assert res["redo"] == 2 and [r["evidence_id"] for r in rows] == ["D2", "D1"]
    assert all("max_chars" not in r and r["retry_reason"] == "상한 때문에 줄임" for r in rows)
    with pytest.raises(ValueError, match="입력에 없는"):
        st.redo(batch, ["Z9"], "x")


def test_inputs_from_chunks_filters_lectures():
    chunks = [{"lecture_id": "6.172_F18_L02", "source_key": "a", "page_no": 1, "text": "abc"},
              {"lecture_id": "6.172_F18_L03", "source_key": "b", "page_no": 2, "text": "de"}]
    rows = st.inputs_from_chunks(chunks, ["6.172_F18_L02"], count)
    assert rows == [{"evidence_id": "a", "lecture_id": "6.172_F18_L02", "course_id": "6.172_F18", "page_no": 1,
                     "evidence_text": "abc", "en_tokens": 3}]
    with pytest.raises(ValueError, match="조각이 없는 강의"):
        st.inputs_from_chunks(chunks, ["6.172_F18_L09"], count)
