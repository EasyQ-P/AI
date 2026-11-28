import pytest
import val_gold as vg

EV = {
    "T1": {"evidence_type": "TRANSCRIPT", "evidence_text": "발화 1", "page_no": None},
    "T2": {"evidence_type": "TRANSCRIPT", "evidence_text": "발화 2", "page_no": None},
    "D1": {"evidence_type": "DOCUMENT", "evidence_text": "slide", "page_no": 3},
}


def val_row(qid, label, gold, cands=("T1", "D1", "T2")):
    return {
        "eval_question_id": qid, "course_id": "6.0001_F16", "lecture_id": "L1", "question_text": f"질문 {qid}",
        "candidates": list(cands), "label": label, "target": int(label == "ANSWERABLE"),
        "gold_evidence_ids": gold, "gold_in_candidates": None, "label_source": "LLM_HUMAN",
        "label_reviewer1": None, "label_reviewer2": None, "source": "MIT_OCW", "question_source": "SYNTHETIC",
        "split": "VALIDATION", "dataset_version": None, "question_type": "개념",
        "synth_evidence_id": "T1", "synth_evidence_text": "x", "retrieval_config_version": "rc-v1",
    }


def pairs_for(rows):
    return {r["eval_question_id"]: {"question_text": r["question_text"], "question_lang": "ko",
                                    "has_english_term": True, "answer_hint": "힌트"} for r in rows}


def test_finalize_shape_and_synth_gold():
    val = [val_row("a", "ANSWERABLE", ["T1"]), val_row("b", "ANSWERABLE", ["X9"]), val_row("c", "OPINION", [])]
    out, meta = vg.finalize(val, EV, pairs_for(val), None)
    assert list(out[0]) == vg.EVAL_FIELDS
    c = out[0]["candidates"]
    assert [x["rank"] for x in c] == [1, 2, 3]
    assert c[1] == {"evidence_id": "D1", "evidence_type": "DOCUMENT", "evidence_text": "slide", "page_no": 3,
                    "start_ms": None, "end_ms": None, "rank": 2}
    assert (out[0]["gold_evidence_ids"], out[0]["gold_in_candidates"]) == (["T1"], True)
    # 합성 원본이 후보 밖이면 정답 근거 없음
    assert (out[1]["gold_evidence_ids"], out[1]["gold_in_candidates"]) == ([], False)
    assert (out[2]["gold_evidence_ids"], out[2]["gold_in_candidates"]) == ([], False)
    assert out[0]["question_lang"] == "ko" and out[0]["has_english_term"] is True
    assert meta["answerable_without_gold"] == ["b"] and meta["escalate"] == 1


def test_finalize_with_sheet_and_checks():
    val = [val_row("a", "ANSWERABLE", ["T1"]), val_row("c", "OPINION", [])]
    out, meta = vg.finalize(val, EV, pairs_for(val), {"a": ["T1", "T2"]})
    assert out[0]["gold_evidence_ids"] == ["T1", "T2"]
    assert meta["gold_changes_vs_synth"] == {"added": 1, "questions": 1}
    with pytest.raises(ValueError, match="후보 밖"):
        vg.finalize(val, EV, pairs_for(val), {"a": ["D9"]})
    with pytest.raises(ValueError, match="확인표에 없는"):
        vg.finalize(val, EV, pairs_for(val), {})
    with pytest.raises(ValueError, match="답변 가능이 아닌"):
        vg.finalize(val, EV, pairs_for(val), {"a": ["T1"], "c": []})
    with pytest.raises(ValueError, match="본문을 찾지 못함"):
        vg.finalize([val_row("a", "ANSWERABLE", ["T1"], cands=("T1", "Z1"))], EV, pairs_for(val), None)


def test_check_candidates_rejects_final_or_bad():
    with pytest.raises(ValueError, match="ID 목록이 아님"):
        vg.check_candidates([{**val_row("a", "OPINION", []), "candidates": [{"evidence_id": "T1"}]}])
    with pytest.raises(ValueError, match="중복"):
        vg.check_candidates([val_row("a", "OPINION", [], cands=("T1", "T1"))])


def test_sheet_roundtrip(tmp_path):
    pytest.importorskip("openpyxl")
    val = [val_row("a", "ANSWERABLE", ["T1"]), val_row("c", "OPINION", [])]
    rows = vg.sheet_rows(val, EV, {"a": "힌트"})
    assert len(rows) == 3 and [r[8] for r in rows] == ["O", None, None]  # 답변 가능만, 합성 원본에 O
    path = tmp_path / "g.xlsx"
    vg.write_sheet(path, rows)
    with pytest.raises(FileExistsError):
        vg.write_sheet(path, rows)
    assert vg.read_gold_sheet(path) == {"a": ["T1"]}

    from openpyxl import load_workbook
    wb = load_workbook(path)
    ws = wb[vg.SHEET]
    ws.cell(2, 9).value = None  # T1 지움
    ws.cell(4, 9).value = "o"  # T2 추가(소문자도 허용)
    wb.save(path)
    assert vg.read_gold_sheet(path) == {"a": ["T2"]}
    ws.cell(3, 9).value = "X"
    wb.save(path)
    with pytest.raises(ValueError, match="확인표 확인 필요"):
        vg.read_gold_sheet(path)
