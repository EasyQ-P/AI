import json
import re

import answer_compare as ac
import pytest


def transcript(i, start_ms, text, lecture="L1"):
    return {"evidence_id": f"{lecture}_T{i:04d}", "lecture_id": lecture, "start_ms": start_ms, "chunk_index": i,
            "evidence_text_ko": text}


def slide(page, idx, text, lecture="L1"):
    return {"source_key": f"{lecture}_D1_{page}_{idx}", "lecture_id": lecture, "page_no": page, "chunk_index": idx,
            "text": text}


@pytest.fixture
def corpus():
    return ac.Corpus([transcript(2, 20_000, "둘" * 400), transcript(1, 10_000, "하나"), transcript(3, 30_000, "셋")],
                     [slide(1, 1, "표지"), slide(2, 1, "힙은 트리")])


def question(qid="q1", gold=("L1_T0002",), ranks=("L1_T0003", "L1_T0002", "L1_T0001", "L1_D1_2_1"), corpus=None):
    texts = {cid: corpus.by_id[cid]["text"] for cid in ranks}
    return {"eval_question_id": qid, "lecture_id": "L1", "label": "ANSWERABLE", "source": "MIT_OCW",
            "gold_in_candidates": True, "gold_evidence_ids": list(gold), "question_text": "힙이 뭐예요?",
            "candidates": [{"evidence_id": cid, "rank": i + 1, "evidence_text": texts[cid]}
                           for i, cid in enumerate(ranks)]}


def test_context_uses_neighbours_in_time_order(corpus):
    before, after = corpus.context("L1_T0002")
    assert (before, after) == ("하나", "셋")
    assert corpus.context("L1_T0001") == ("", "둘" * 300)   # 뒤 조각 앞 300자
    assert corpus.context("L1_D1_2_1") == ("표지", "")        # 교안은 교안끼리


def test_pick_evidence_keeps_gold_and_rank_order():
    row = {"gold_evidence_ids": ["g"], "candidates": [{"evidence_id": c, "rank": r} for r, c in
                                                      enumerate(["a", "b", "c", "d", "e", "g"], 1)]}
    assert ac.pick_evidence(row) == ["a", "b", "c", "d", "g"]


def test_location_label_matches_backend():
    assert ac.location_label("DOCUMENT", 9, None) == "교안 p.9"
    assert ac.location_label("TRANSCRIPT", None, 65_000) == "발화 1:05"
    assert ac.location_label("TRANSCRIPT", None, 3_725_000) == "발화 1:02:05"


EVIDENCE = [{"source_type": "TRANSCRIPT", "label": "발화 0:20", "page_no": None, "start_ms": 20_000, "text": "근거1"},
            {"source_type": "DOCUMENT", "label": "교안 p.2", "page_no": 2, "start_ms": None, "text": "근거2"}]


def test_postprocess_answer_drops_unknown_citations_and_extra_sentences():
    text = "ANSWER\n가예요 [1]. 나예요 [7]. 다예요 [2]. 라예요 [1]. 마예요 [2]."
    res = ac.postprocess(text, "end_turn", EVIDENCE)
    assert res["outcome"] == "AI_ANSWERED"
    assert res["answer"] == "가예요 [1]. 나예요 . 다예요 [2]. 라예요 [1]."
    assert [c["citation_no"] for c in res["citations"]] == [1, 2]
    assert res["citations"][1]["location_label"] == "교안 p.2"


@pytest.mark.parametrize("text,stop,reason", [
    ("INSUFFICIENT", "end_turn", "SECOND_STAGE_INSUFFICIENT"),
    ("ANSWER\n인용 없는 답이에요.", "end_turn", "CITATION_INVALID"),
    ("ANSWER", "end_turn", "CITATION_INVALID"),
    (None, "errored", "PROVIDER_FAILURE"),
    ("ANSWER\n답 [1].", "refusal", "PROVIDER_FAILURE"),
])
def test_postprocess_escalations(text, stop, reason):
    assert ac.postprocess(text, stop, EVIDENCE) == {"outcome": "ESCALATED", "reason": reason}


def test_prepare_writes_both_versions_and_corpus(tmp_path, corpus):
    qs = tmp_path / "validation.jsonl"
    ac.write_jsonl(qs, [question("q1", corpus=corpus), {**question("q2", corpus=corpus), "label": "OPINION"}])
    tdir, sdir = tmp_path / "t", tmp_path / "s"
    ac.write_jsonl(tdir / "a.jsonl", [transcript(1, 10_000, "하나"), transcript(2, 20_000, "둘" * 400),
                                      transcript(3, 30_000, "셋")])
    ac.write_jsonl(sdir / "a.jsonl", [slide(1, 1, "표지"), slide(2, 1, "힙은 트리")])
    out = tmp_path / "out"
    ac.main(["prepare", "--questions", str(qs), "--transcripts", str(tdir), "--slides", str(sdir),
             "--out-dir", str(out)])
    reqs = ac.read_jsonl(out / "requests.jsonl")
    assert [r["custom_id"] for r in reqs] == ["answer-v1__0000", "answer-v2__0000"]   # OPINION 제외
    assert reqs[0]["params"]["max_tokens"] == 1024 and reqs[0]["params"]["output_config"] == {"effort": "low"}
    assert "<evidence>" in reqs[1]["params"]["messages"][0]["content"]
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert [e["chunk_id"] for e in meta["index"]["q1"]["evidence"]] == ["L1_T0003", "L1_T0002", "L1_T0001", "L1_D1_2_1"]
    assert len(ac.read_jsonl(out / "corpus" / "transcript" / "transcript.jsonl")) == 3
    assert ac.read_jsonl(out / "corpus" / "slides.jsonl")[1]["text"] == "힙은 트리"


def test_custom_id_matches_batch_rule():
    assert re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", ac.custom_id("answer-v2", 12))


def test_aihub_rows_stop_before_api():
    with pytest.raises(SystemExit):
        ac.select_questions([{"source": "AIHUB", "label": "ANSWERABLE"}], "ANSWERABLE", None)


def test_summarize_counts_and_writes_rows():
    info = {"lecture_id": "L1", "label": "ANSWERABLE", "evidence": EVIDENCE}
    meta = {"versions": ["answer-v1"], "index": {"q1": info, "q2": info}}
    results = {"answer-v1__0000": {"text": "ANSWER\n가예요 [1]. 나예요.", "stop_reason": "end_turn",
                                 "input_tokens": 1000, "output_tokens": 100},
               "answer-v1__0001": {"text": "INSUFFICIENT", "stop_reason": "end_turn"}}
    s = ac.summarize(meta, results)["summary"]["answer-v1"]
    assert s["counts"] == {"AI_ANSWERED": 1, "SECOND_STAGE_INSUFFICIENT": 1}
    assert s["answered_rate"] == 0.5 and s["sentence_citation_rate"] == 0.5
    assert s["cost_usd_batch"] == round((1000 * 2 + 100 * 10) / 1e6 / 2, 4)


def test_prepare_v3_numbers_neighbor_pieces(tmp_path, corpus):
    qs = tmp_path / "validation.jsonl"
    ac.write_jsonl(qs, [question("q1", corpus=corpus)])
    tdir, sdir = tmp_path / "t", tmp_path / "s"
    ac.write_jsonl(tdir / "a.jsonl", [transcript(1, 10_000, "하나"), transcript(2, 20_000, "둘" * 400),
                                      transcript(3, 30_000, "셋")])
    ac.write_jsonl(sdir / "a.jsonl", [slide(1, 1, "표" * 400), slide(2, 1, "힙은 트리")])
    out = tmp_path / "out"
    ac.main(["prepare", "--questions", str(qs), "--transcripts", str(tdir), "--slides", str(sdir),
             "--versions", "answer-v3", "--out-dir", str(out)])
    ev = json.loads((out / "meta.json").read_text(encoding="utf-8"))["index"]["q1"]["evidence_v3"]
    # 발화 1~3은 모두 고른 근거라 그대로, 교안 p.2 앞에 p.1 조각 끝 300자가 따로 번호를 받는다
    assert [(e["chunk_id"], e["part"]) for e in ev] == [
        ("L1_T0003", ""), ("L1_T0002", ""), ("L1_T0001", ""), ("L1_D1_1_1", "end"), ("L1_D1_2_1", "")]
    assert ev[1]["text"] == "둘" * 400 and ev[3]["text"] == "표" * 300 and ev[3]["label"] == "교안 p.1"
    content = ac.read_jsonl(out / "requests.jsonl")[0]["params"]["messages"][0]["content"]
    assert "[4] SLIDE 교안 p.1 (end part)" in content and "<before>" not in content
    # 인용 [4]는 앞 조각 300자를 excerpt로 저장한다
    res = ac.postprocess("ANSWER\n표예요 [4].", "end_turn", ev)
    assert res["citations"][0]["location_label"] == "교안 p.1" and res["citations"][0]["excerpt"] == "표" * 300


def test_service_questions_use_selected_evidence(tmp_path):
    corpus = ac.Corpus([transcript(1, 10_000, "하나"), transcript(2, 20_000, "둘")], [slide(1, 1, "힙은 트리")])
    exp = tmp_path / "export"
    ac.write_jsonl(exp / "chunks.jsonl", [
        {"chunk_id": "s-t2", "source_type": "TRANSCRIPT", "start_ms": 20_000, "content": "둘"},
        {"chunk_id": "s-d1", "source_type": "DOCUMENT", "start_ms": None, "content": "힙은 트리 "}])
    ac.write_jsonl(exp / "decisions.jsonl", [
        {"question_id": "u1", "decision_snapshot": {"selected_evidence_ids": ["s-d1", "s-t2"]}},
        {"question_id": "u2", "decision_snapshot": {"selected_evidence_ids": []}},
        {"question_id": "u3", "decision_snapshot": {"selected_evidence_ids": ["s-t2"]}}])
    res = tmp_path / "results.jsonl"
    ac.write_jsonl(res, [
        {"question_id": "u1", "eval_question_id": "q1", "lecture_id": "L1", "outcome": "AI_ANSWERED"},
        {"question_id": "u2", "eval_question_id": "q2", "lecture_id": "L1", "outcome": "ESCALATED"},   # 판정 이관
        {"question_id": "u3", "eval_question_id": "q3", "lecture_id": "L1", "outcome": "ESCALATED"}])  # 답변 단계 이관
    tests = [{"eval_question_id": q, "lecture_id": "L1", "label": "ANSWERABLE", "question_text": "?"}
             for q in ("q1", "q2", "q3")]
    qs = ac.service_questions(tests, res, exp, corpus)
    assert [q["eval_question_id"] for q in qs] == ["q1", "q3"]
    assert [e["chunk_id"] for e in ac.evidence_items(qs[0], corpus)] == ["L1_D1_1_1", "L1_T0002"]


def test_service_questions_stop_on_ambiguous_slide_text(tmp_path):
    corpus = ac.Corpus([], [slide(1, 1, "같은 글"), slide(2, 1, "같은 글")])
    exp = tmp_path / "export"
    ac.write_jsonl(exp / "chunks.jsonl", [{"chunk_id": "s1", "source_type": "DOCUMENT", "start_ms": None,
                                           "content": "같은 글"}])
    ac.write_jsonl(exp / "decisions.jsonl", [{"question_id": "u1",
                                              "decision_snapshot": {"selected_evidence_ids": ["s1"]}}])
    res = tmp_path / "results.jsonl"
    ac.write_jsonl(res, [{"question_id": "u1", "eval_question_id": "q1", "lecture_id": "L1", "outcome": "AI_ANSWERED"}])
    with pytest.raises(SystemExit):
        ac.service_questions([{"eval_question_id": "q1", "lecture_id": "L1", "label": "ANSWERABLE"}], res, exp, corpus)
