import make_upload as mu
import pytest


def train_row(pid, source="MIT_OCW", course="6.006_S20", **kw):
    row = {f: None for f in mu.TRAIN_FIELDS if f not in mu.OPTIONAL_NULL_FIELDS}
    row.update(pair_id=pid, source=source, course_id=course, label="ANSWERABLE", contains_aihub=False,
               evidence_lang="en", split="TRAIN")
    row.update(kw)
    return row


def val_row(qid, course="6.0001_F16"):
    return {"eval_question_id": qid, "course_id": course, "split": "VALIDATION", "dataset_version": None,
            "label": "OPINION", "candidates": [{"evidence_id": "T1"}]}


CHUNKS = [{"lecture_id": "6.0001_F16_L01", "source_key": "a"}, {"lecture_id": "6.172_F18_L01", "source_key": "b"}]


def test_assemble_fields_version_and_chunks():
    ko = train_row("p1:ko", evidence_lang="ko", label_reviewer1=None)
    built = mu.assemble([[train_row("p1")], [ko]], [val_row("q1")], None, CHUNKS,
                        {"match_criteria": {"x": 1}}, "ds-draft-6")
    t = built["train"]
    assert [r["pair_id"] for r in t] == ["p1", "p1:ko"]
    assert list(t[0]) == mu.TRAIN_FIELDS and t[0]["label_reviewer1"] is None
    assert {r["dataset_version"] for r in t + built["validation"]} == {"ds-draft-6"}
    assert [c["source_key"] for c in built["chunks"]] == ["a"]  # 시험셋 없으면 6.0001만
    assert built["chunk_meta"]["match_criteria"] == {"x": 1}
    assert built["chunk_meta"]["counts"] == {"chunks": 1, "by_course": {"6.0001_F16": 1}}


def test_assemble_rejects_problems():
    with pytest.raises(ValueError, match="pair_id 중복"):
        mu.assemble([[train_row("p1")], [train_row("p1")]], [val_row("q1")], None, CHUNKS, {}, "v")
    with pytest.raises(ValueError, match="같은 강좌"):
        mu.assemble([[train_row("p1", course="6.0001_F16")]], [val_row("q1")], None, CHUNKS, {}, "v")
    with pytest.raises(ValueError, match="ID 목록"):
        mu.assemble([[train_row("p1")]], [{**val_row("q1"), "candidates": ["T1"]}], None, CHUNKS, {}, "v")
    with pytest.raises(ValueError, match="학습 필드 없음"):
        bad = train_row("p1")
        del bad["question_type"]
        mu.assemble([[bad]], [val_row("q1")], None, CHUNKS, {}, "v")
    with pytest.raises(ValueError, match="조각이 없음"):
        mu.assemble([[train_row("p1")]], [val_row("q1")], None, CHUNKS[1:], {}, "v")


def test_assemble_with_test_keeps_test_course_chunks():
    test = [{**val_row("t1", course="6.172_F18"), "split": "TEST"}]
    built = mu.assemble([[train_row("p1")]], [val_row("q1")], test, CHUNKS, {}, "v")
    assert len(built["chunks"]) == 2 and built["test"][0]["dataset_version"] == "v"
