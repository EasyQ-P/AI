import pytest
import val_review as vr

HEAD = ["번호", "라벨(LLM)", "검수자1 (맞음/틀림)", "검수자2 (맞음/틀림)", "올바른 라벨", "메모", "eval_question_id"]


def sheet_row(qid, llm, judge, fix=None):
    return {"라벨(LLM)": llm, "검수자1 (맞음/틀림)": judge, "올바른 라벨": fix, "eval_question_id": qid}


def val_row(qid, label):
    return {
        "eval_question_id": qid,
        "label": label,
        "target": int(label == "ANSWERABLE"),
        "gold_evidence_ids": ["c1"] if label == "ANSWERABLE" else [],
        "gold_in_candidates": None,
        "label_source": "LLM",
        "candidates": ["c1", "c2"],
    }


def test_to_fixes_actions_and_spacing():
    rows = [
        sheet_row("q1", "답변 가능", "맞음"),
        sheet_row("q2", "답변 가능", "틀림", "근거부족"),
        sheet_row("q3", "근거 부족", "틀림", "근거 부족 "),  # 원래와 같음 → 오류 확인은 아래 테스트
        sheet_row("q4", "의견", "맞음", "제외"),
        sheet_row("q5", "의견", "틀림", "제외"),
        sheet_row("q6", "근거 부족", "맞음", "근거부족"),  # 맞음 + 같은 라벨은 허용
    ]
    with pytest.raises(ValueError, match="q3"):
        vr.to_fixes(rows)
    fixes = vr.to_fixes([r for r in rows if r["eval_question_id"] != "q3"])
    got = {f["eval_question_id"]: (f["action"], f["label"]) for f in fixes}
    assert got == {
        "q1": ("ok", "ANSWERABLE"),
        "q2": ("relabel", "INSUFFICIENT_EVIDENCE"),
        "q4": ("drop", None),
        "q5": ("drop", None),
        "q6": ("ok", "INSUFFICIENT_EVIDENCE"),
    }


@pytest.mark.parametrize("row", [
    sheet_row("q1", "의견", None),  # 판정 없음
    sheet_row("q1", "의견", "틀림"),  # 올바른 라벨 없음
    sheet_row("q1", "의견", "맞음", "답변 가능"),  # 맞음인데 다른 라벨
    sheet_row("q1", "모름", "맞음"),  # 모르는 LLM 라벨
])
def test_to_fixes_rejects_bad_rows(row):
    with pytest.raises(ValueError, match="검수표 확인 필요"):
        vr.to_fixes([row])


def test_apply_fixes_labels_gold_and_meta(monkeypatch):
    monkeypatch.setattr(vr, "MIN_ESCALATE", 2)
    val = [val_row("q1", "ANSWERABLE"), val_row("q2", "ANSWERABLE"), val_row("q3", "INSUFFICIENT_EVIDENCE"),
           val_row("q4", "OPINION")]
    fixes = [
        {"eval_question_id": "q1", "action": "ok", "label": "ANSWERABLE", "llm_label": "ANSWERABLE"},
        {"eval_question_id": "q2", "action": "relabel", "label": "INSUFFICIENT_EVIDENCE", "llm_label": "ANSWERABLE"},
        {"eval_question_id": "q3", "action": "relabel", "label": "ANSWERABLE", "llm_label": "INSUFFICIENT_EVIDENCE"},
        {"eval_question_id": "q4", "action": "drop", "label": None, "llm_label": "OPINION"},
    ]
    out, meta = vr.apply_fixes(val, fixes)
    by = {r["eval_question_id"]: r for r in out}
    assert list(by) == ["q1", "q2", "q3"]
    assert all(r["label_source"] == "LLM_HUMAN" for r in out)
    assert by["q1"]["gold_evidence_ids"] == ["c1"]
    assert (by["q2"]["label"], by["q2"]["target"], by["q2"]["gold_evidence_ids"]) == ("INSUFFICIENT_EVIDENCE", 0, [])
    assert (by["q3"]["label"], by["q3"]["target"], by["q3"]["gold_evidence_ids"]) == ("ANSWERABLE", 1, [])
    assert by["q3"]["candidates"] == ["c1", "c2"] and by["q3"]["gold_in_candidates"] is None
    assert meta["dropped"] == ["q4"] and meta["needs_gold"] == ["q3"]
    assert meta["escalate"] == 1 and meta["escalate_ok"] is False
    assert val[1]["label"] == "ANSWERABLE"  # 입력은 바꾸지 않는다


def test_apply_fixes_requires_full_matching_review():
    val = [val_row("q1", "ANSWERABLE"), val_row("q2", "OPINION")]
    ok = {"eval_question_id": "q1", "action": "ok", "label": "ANSWERABLE", "llm_label": "ANSWERABLE"}
    with pytest.raises(ValueError, match="검수 결과가 없는"):
        vr.apply_fixes(val, [ok])
    with pytest.raises(ValueError, match="검증셋에 없는"):
        vr.apply_fixes(val[:1], [ok, {**ok, "eval_question_id": "q9"}])
    with pytest.raises(ValueError, match="LLM 라벨이 검증셋 라벨과 다름"):
        vr.apply_fixes(val[:1], [{**ok, "llm_label": "OPINION"}])


def test_read_sheet_roundtrip(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "검수"
    ws.append(HEAD)
    ws.append([1, "의견", "맞음", None, None, None, "q1"])
    ws.append([None] * len(HEAD))  # 빈 행은 건너뛴다
    path = tmp_path / "r.xlsx"
    wb.save(path)
    rows = vr.read_sheet(path)
    assert [r["eval_question_id"] for r in rows] == ["q1"]
    assert vr.to_fixes(rows)[0]["action"] == "ok"
