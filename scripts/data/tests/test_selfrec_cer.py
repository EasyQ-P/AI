import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import selfrec_cer as sc  # noqa: E402


def test_norm_and_pages_drop_markers_parens_and_supplement_tag():
    script = "동의합니다.\n[교안 1] 메타 데이터(읽지 않음)는, 자료!\n[교안 2]【보충】 MODS 형식."
    ref, pages = sc.norm_with_pages(script)
    assert ref == "동의합니다메타데이터는자료MODS형식"
    assert pages == {1: len("동의합니다"), 2: len("동의합니다메타데이터는자료")}


def test_edit_distance_free_ends():
    assert sc.edit_distance_free_ends("가나다", "가나다") == 0
    assert sc.edit_distance_free_ends("가나다", "xx가나다yy") == 0  # 인식 결과 앞뒤는 안 셈
    assert sc.edit_distance_free_ends("가나다", "가다") == 1  # 삭제
    assert sc.edit_distance_free_ends("가나다", "가나x다") == 1  # 삽입
    assert sc.edit_distance_free_ends("가나다라", "가너다라") == 1  # 대체
    assert sc.edit_distance_free_ends("", "abc") == 0


def _row(no, ref, stt, judge, said=None):
    return {"no": no, "ref": ref, "stt": stt, "judge": judge, "said": said}


def test_apply_judgments_said_spell_wrong_and_page_shift():
    ref, pages = "가나다라마바사아", {1: 0, 2: 4}
    rows = [_row(1, "가【나】", "가【너】", "STT 틀림"),
            _row(2, "【다】라", "【3】라", "띄어쓰기·표기만"),
            _row(3, "마【바】", "마【파】", "내가 다르게 말함", "바바"),
            _row(4, "【사】아", "【자】아", "둘 다", "차")]
    new, pages2, counts, lo, hi = sc.apply_judgments(ref, pages, rows, 0, len(ref))
    assert new == "가나3라마바바차아"
    assert counts == {sc.SAID: 1, sc.BOTH: 1, sc.SPELL: 1, sc.STT_WRONG: 1}
    assert pages2 == {1: 0, 2: 4} and (lo, hi) == (0, len(new))


def test_apply_judgments_overlapping_context_and_said_forms():
    # 이웃 행의 문맥이 겹쳐도 【】 자리만 바뀜. G칸: 【】만 / D칸 전체 고쳐 씀 / '-'(말 안 함)
    ref = "가나다라마바"
    rows = [_row(1, "가【나】다라", "가【너】다라", "내가 다르게 말함", "가너다라"),
            _row(2, "나【다】라", "나【】라", "내가 다르게 말함", "-"),
            _row(3, "라【마】바", "라【무】바", "내가 다르게 말함", "【뭐】")]
    new, _, counts, _, _ = sc.apply_judgments(ref, {1: 0}, rows, 0, len(ref))
    assert new == "가너라뭐바" and counts[sc.SAID] == 3


def test_apply_judgments_empty_mark_is_insertion_point():
    rows = [_row(1, "가【】나", "가【x】나", "띄어쓰기·표기만")]
    new, pages, _, _, hi = sc.apply_judgments("가나다", {1: 0, 2: 1}, rows, 0, 3)
    assert new == "가x나다" and pages == {1: 0, 2: 1} and hi == 4


def test_apply_judgments_outside_segment_ignored_inside_empty_rejected():
    ref, pages = "가나다라마바", {1: 0, 2: 3}
    rows = [_row(1, "가【나】", "가【너】", None), _row(2, "라【마】", "라【머】", "STT 틀림")]
    new, _, counts, _, _ = sc.apply_judgments(ref, pages, rows, 3, 6)  # 1번은 구간 밖이라 판정 없어도 됨
    assert new == ref and counts[sc.STT_WRONG] == 1
    with pytest.raises(ValueError, match="판정"):
        sc.apply_judgments(ref, pages, rows, 0, 6)
    with pytest.raises(ValueError, match="G칸"):
        sc.apply_judgments(ref, pages, [_row(1, "가【나】", "가【너】", "내가 다르게 말함")], 0, 6)
    with pytest.raises(ValueError, match="못 찾음"):
        sc.apply_judgments(ref, pages, [_row(1, "없【는】글", "x", "STT 틀림")], 0, 6)


def test_hyp_with_times_and_ms_at():
    hyp, spans = sc.hyp_with_times([{"start_ms": 0, "end_ms": 900, "text": "가 나."},
                                    {"start_ms": 900, "end_ms": 2000, "text": "다라"}])
    assert hyp == "가나다라"
    assert sc.ms_at(spans, 1) == 0 and sc.ms_at(spans, 2) == 900


def test_service_chunks_filter_sort_and_reject_mixed_sessions():
    rows = [{"chunk_id": "b", "session_id": "s1", "source_type": "TRANSCRIPT", "start_ms": 30000, "end_ms": 61000,
             "content": "다라"},
            {"chunk_id": "a", "session_id": "s1", "source_type": "TRANSCRIPT", "start_ms": 0, "end_ms": 30000,
             "content": "가 나."},
            {"chunk_id": "d", "session_id": "s1", "source_type": "DOCUMENT", "start_ms": None, "end_ms": None,
             "content": "교안"}]
    finals = sc.service_chunks(rows)
    assert [f["text"] for f in finals] == ["가 나.", "다라"]
    assert sc.hyp_with_times(finals)[0] == "가나다라"
    other = dict(rows[0], session_id="s2")
    with pytest.raises(SystemExit):
        sc.service_chunks([*rows, other])
    assert len(sc.service_chunks([*rows, other], session_id="s2")) == 1
