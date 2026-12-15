"""답변 프롬프트 비교용 답변 만들기 (answer-v1 · v2 · v3) — 로컬 PC 전용.

근거 충실도(9.1 2))는 엄윤종 faithfulness.py가 채점한다. 이 스크립트는 그 채점 입력(results.jsonl)을 만든다:
같은 질문 · 같은 근거로 프롬프트 버전마다 서비스와 같은 요청(Sonnet, max_tokens 1024, effort low)을 보내고,
서비스와 같은 후처리(첫 줄 판정 · 4문장 · 없는 인용 번호 지움 · 유효 인용 0개면 이관)를 한다.

근거 고르기(서비스 판정의 근사): 정답 근거(gold) + 검색 순위가 높은 후보로 5개를 채워 검색 순위 순서로 둔다.
앞뒤 문맥은 서비스 worker(qa.py context)처럼 같은 강의의 앞 · 뒤 조각에서 300자씩.
answer-v3는 그 300자를 읽기 전용 문맥 대신 번호 붙은 근거로 넘긴다(인용 가능, evidence_items_v3).
→ 점수는 "v1 대비 v2" 비교용이다. 9.1 공식 수치는 서비스 재측정으로 낸다.

AI Hub 행(source = AIHUB)이 하나라도 있으면 외부 API로 보내지 않고 멈춘다.

사용(키는 환경 변수 ANTHROPIC_API_KEY, 명령줄에 넣지 않는다):
    uv run python scripts/eval/answer_compare.py prepare --questions data/local/ds-v2/validation.jsonl \
        --transcripts data/raw/easyq_ai2_search_pack/index/transcripts \
        --slides data/raw/easyq_ai2_search_pack/index/slides-v4 --limit 30 --out-dir data/local/answer-cmp/val30
    uv run --with anthropic python scripts/eval/answer_compare.py submit --out-dir data/local/answer-cmp/val30
    uv run --with anthropic python scripts/eval/answer_compare.py collect --out-dir data/local/answer-cmp/val30
그 뒤 버전마다 faithfulness.py --results {out-dir}/{version}/results.jsonl --test {questions}
    --transcript {out-dir}/corpus/transcript --slides {out-dir}/corpus/slides.jsonl --out {out-dir}/{version}/faith
"""

import argparse
import json
import random
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "retrieval" / "src"))

from retrieval.prompts import AnswerEvidence, expand_with_neighbors, get_answer_prompt  # noqa: E402

LLM_MODEL = "claude-sonnet-5-5"
MAX_TOKENS = 1024                   # 서비스와 같게(backend worker qa.py generate_answer)
OUTPUT_CONFIG = {"effort": "low"}   # 서비스와 같게(backend worker llm.py)
TOP_K = 5
CONTEXT_CHARS = 300
MAX_SENTENCES = 4
EXCERPT_LIMIT = 500
PRICE_PER_MTOK = (2.0, 10.0)        # Sonnet 5.5 입력 · 출력, 배치는 절반
SEED = 42


def read_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


# ---- 근거 · 문맥 -----------------------------------------------------------------------


def location_label(source_type: str, page_no, start_ms) -> str:
    """backend easyq_common.candidates.location_label과 같은 규칙."""
    if source_type == "DOCUMENT":
        return f"교안 p.{page_no}"
    seconds = int(start_ms or 0) // 1000
    hours, rest = divmod(seconds, 3600)
    return f"발화 {hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"발화 {rest // 60}:{rest % 60:02d}"


class Corpus:
    """강의별 발화 · 교안 조각 순서. 발화는 start_ms 순(서비스와 같음), 교안은 쪽 · 조각 순."""

    def __init__(self, transcript_rows: list[dict], slide_rows: list[dict]):
        self.by_id: dict[str, dict] = {}
        self.order: dict[tuple[str, str], list[str]] = {}
        for r in sorted(transcript_rows, key=lambda r: (r["lecture_id"], r["start_ms"])):
            cid = r["evidence_id"]
            self.by_id[cid] = {"chunk_id": cid, "lecture_id": r["lecture_id"], "source_type": "TRANSCRIPT",
                               "page_no": None, "start_ms": r["start_ms"], "chunk_index": r.get("chunk_index"),
                               "text": r.get("evidence_text_ko") or r.get("text") or ""}
            self.order.setdefault((r["lecture_id"], "TRANSCRIPT"), []).append(cid)
        for r in sorted(slide_rows, key=lambda r: (r["lecture_id"], r["page_no"], r["chunk_index"])):
            cid = r["source_key"]
            self.by_id[cid] = {"chunk_id": cid, "lecture_id": r["lecture_id"], "source_type": "DOCUMENT",
                               "page_no": r["page_no"], "start_ms": None, "chunk_index": r["chunk_index"],
                               "text": r.get("text") or ""}
            self.order.setdefault((r["lecture_id"], "DOCUMENT"), []).append(cid)
        self.pos = {cid: i for ids in self.order.values() for i, cid in enumerate(ids)}

    def neighbor(self, cid: str, step: int) -> str | None:
        c = self.by_id[cid]
        ids = self.order[(c["lecture_id"], c["source_type"])]
        i = self.pos[cid] + step
        return ids[i] if 0 <= i < len(ids) else None

    def context(self, cid: str) -> tuple[str, str]:
        c = self.by_id[cid]
        ids = self.order[(c["lecture_id"], c["source_type"])]
        i = self.pos[cid]
        before = self.by_id[ids[i - 1]]["text"][-CONTEXT_CHARS:] if i > 0 else ""
        after = self.by_id[ids[i + 1]]["text"][:CONTEXT_CHARS] if i + 1 < len(ids) else ""
        return before, after


def _jsonl_files(paths: list[Path]) -> list[Path]:
    return [f for p in paths for f in (sorted(p.glob("*.jsonl")) if p.is_dir() else [p])]


def load_corpus(transcripts: list[Path], slides: list[Path]) -> Corpus:
    """발화 · 교안 조각(폴더면 안의 *.jsonl 전부, 파일이면 그 파일). 여러 개 줄 수 있다."""
    return Corpus([r for f in _jsonl_files(transcripts) for r in read_jsonl(f)],
                  [r for f in _jsonl_files(slides) for r in read_jsonl(f)])


def pick_evidence(row: dict) -> list[str]:
    """정답 근거 + 검색 순위 상위로 최대 5개, 검색 순위 순서."""
    cands = sorted(row["candidates"], key=lambda c: c["rank"])
    ids = [c["evidence_id"] for c in cands]
    gold = [g for g in row.get("gold_evidence_ids") or [] if g in ids][:TOP_K]
    chosen = list(dict.fromkeys(gold + ids))[:TOP_K]
    return sorted(chosen, key=ids.index)


def evidence_items(row: dict, corpus: Corpus) -> list[dict]:
    if "service_evidence_ids" in row:   # 서비스가 실제로 넘긴 근거(--service-results)
        return _items(row["service_evidence_ids"], corpus)
    texts = {c["evidence_id"]: c["evidence_text"] for c in row["candidates"]}
    ids = pick_evidence(row)
    for cid in ids:
        if corpus.by_id[cid]["text"] != texts[cid]:
            raise SystemExit(f"후보 글이 조각 파일과 다름: {cid}")
    return _items(ids, corpus)


def _items(ids: list[str], corpus: Corpus) -> list[dict]:
    items = []
    for cid in ids:
        c = corpus.by_id[cid]
        before, after = corpus.context(cid)
        items.append({**c, "label": location_label(c["source_type"], c["page_no"], c["start_ms"]),
                      "before": before, "after": after})
    return items


def evidence_items_v3(items: list[dict], corpus: Corpus) -> list[dict]:
    """answer-v3: 고른 근거 앞뒤 조각을 번호 붙은 근거로 펼친다. 앞 조각은 끝 300자, 뒤 조각은 앞 300자만 넘기고
    인용되면 그 300자가 excerpt가 된다(채점은 인용한 글만 근거로 본다)."""
    picked = {e["chunk_id"]: e for e in items}
    out = []
    for cid, part in expand_with_neighbors(list(picked), lambda c: corpus.neighbor(c, -1),
                                           lambda c: corpus.neighbor(c, 1)):
        if not part:
            out.append({**picked[cid], "before": "", "after": "", "part": ""})
            continue
        c = corpus.by_id[cid]
        text = c["text"][-CONTEXT_CHARS:] if part == "end" else c["text"][:CONTEXT_CHARS]
        out.append({**c, "text": text, "label": location_label(c["source_type"], c["page_no"], c["start_ms"]),
                    "before": "", "after": "", "part": part})
    return out


def evidence_for(info: dict, version: str) -> list[dict]:
    """버전이 쓰는 근거 목록(인용 번호 = 이 목록의 순서)."""
    return info["evidence_v3"] if get_answer_prompt(version).evidence_format == "v3" else info["evidence"]


# ---- 서비스와 같은 후처리 --------------------------------------------------------------


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?。])\s+", text.strip())
    return [p for p in parts if p.strip()]


def postprocess(text: str | None, stop_reason: str | None, evidence: list[dict]) -> dict:
    """backend qa.py generate_answer와 같은 규칙 → outcome · answer · citations."""
    if text is None or stop_reason == "refusal":
        return {"outcome": "ESCALATED", "reason": "PROVIDER_FAILURE"}
    head = text.lstrip()
    if head.upper().startswith("INSUFFICIENT"):
        return {"outcome": "ESCALATED", "reason": "SECOND_STAGE_INSUFFICIENT"}
    body = text.split("\n", 1)[1] if head.upper().startswith("ANSWER") and "\n" in text else text
    answer = " ".join(split_sentences(body)[:MAX_SENTENCES]).strip()
    cited = sorted({int(n) for n in re.findall(r"\[(\d+)\]", answer)})
    valid = [n for n in cited if 1 <= n <= len(evidence)]
    answer = re.sub(r"\[(\d+)\]", lambda m: m.group(0) if int(m.group(1)) in valid else "", answer).strip()
    if not answer or not valid:
        return {"outcome": "ESCALATED", "reason": "CITATION_INVALID"}
    citations = [{"citation_no": n, "source_type": evidence[n - 1]["source_type"],
                  "location_label": evidence[n - 1]["label"], "page_no": evidence[n - 1]["page_no"],
                  "start_ms": evidence[n - 1]["start_ms"], "excerpt": evidence[n - 1]["text"][:EXCERPT_LIMIT]}
                 for n in valid]
    return {"outcome": "AI_ANSWERED", "answer": answer, "citations": citations}


def sentence_citation_rate(answer: str) -> float:
    sentences = split_sentences(answer)
    return sum(bool(re.search(r"\[\d+\]", s)) for s in sentences) / len(sentences) if sentences else 0.0


# ---- 명령 ------------------------------------------------------------------------------


def custom_id(version: str, n: int) -> str:
    """배치 요청 ID(영문 · 숫자 · _ · - 64자까지). 질문 번호에는 점 등이 있어 meta.json 질문 순서 번호를 쓴다."""
    return f"{version}__{n:04d}"


def service_questions(test_rows: list[dict], results_path: Path, export_dir: Path, corpus: Corpus,
                      skip_ambiguous: bool = False) -> list[dict]:
    """서비스 측정(results.jsonl)에서 답변 생성까지 간 질문 전부(판정이 근거를 골라 넘긴 것: AI 답변 + 답변 단계
    이관), 서비스가 넘긴 근거 그대로(backend-export decisions.jsonl selected_evidence_ids → chunks.jsonl).
    v1이 답한 것만 고르면 v1에 유리한 표본이 되므로 답변 단계 이관도 넣는다.
    서비스 조각은 PC 조각 파일과 강의 · 발화 시작 시각(교안은 글)로 맞추고, 같은 키가 둘 이상이면 멈춘다.
    앞뒤 문맥은 내보내기에 없어 PC 조각 파일로 다시 만든다."""
    if any(r.get("source") == "AIHUB" for r in test_rows):
        raise SystemExit("AI Hub 행이 있어 외부 API로 보내지 않습니다")
    tests = {r["eval_question_id"]: r for r in test_rows}
    decisions = {d["question_id"]: d for d in read_jsonl(export_dir / "decisions.jsonl")}
    chunks = {c["chunk_id"]: c for c in read_jsonl(export_dir / "chunks.jsonl")}
    by_start: dict = {}
    by_text: dict = {}
    for cid, c in corpus.by_id.items():
        if c["source_type"] == "TRANSCRIPT":
            by_start.setdefault((c["lecture_id"], c["start_ms"]), []).append(cid)
        else:
            by_text.setdefault((c["lecture_id"], c["text"].strip()), []).append(cid)
    out, skipped = [], 0
    for r in read_jsonl(results_path):
        decision = decisions.get(r["question_id"])
        selected = (decision or {}).get("decision_snapshot", {}).get("selected_evidence_ids") or []
        if not selected:   # 판정에서 바로 이관(LOW_CONFIDENCE 등): 답변 프롬프트와 무관
            continue
        ids: list[str] | None = []
        for sid in selected:
            c = chunks[sid]
            key = (r["lecture_id"], c["start_ms"]) if c["source_type"] == "TRANSCRIPT" else \
                (r["lecture_id"], c["content"].strip())
            found = (by_start if c["source_type"] == "TRANSCRIPT" else by_text).get(key) or []
            if len(found) > 1 and skip_ambiguous:
                ids = None
                break
            if len(found) != 1 or corpus.by_id[found[0]]["text"].strip() != c["content"].strip():
                raise SystemExit(f"서비스 조각을 조각 파일에서 하나로 못 찾음({len(found)}개): {sid}")
            ids.append(found[0])
        if ids is None:
            skipped += 1
            continue
        t = tests[r["eval_question_id"]]
        out.append({**t, "service_evidence_ids": ids})
    if skipped:
        print(f"같은 글 조각이 여럿이라 뺀 질문 {skipped}개")
    return sorted(out, key=lambda q: q["eval_question_id"])


def select_questions(rows: list[dict], label: str, limit: int | None) -> list[dict]:
    if any(r.get("source") == "AIHUB" for r in rows):
        raise SystemExit("AI Hub 행이 있어 외부 API로 보내지 않습니다")
    picked = [r for r in rows if r.get("label") == label and r.get("gold_in_candidates")]
    picked.sort(key=lambda r: r["eval_question_id"])
    if limit:
        picked = random.Random(SEED).sample(picked, min(limit, len(picked)))
        picked.sort(key=lambda r: r["eval_question_id"])
    return picked


def cmd_prepare(args: argparse.Namespace) -> None:
    prompts = [get_answer_prompt(v) for v in args.versions.split(",")]
    corpus = load_corpus(args.transcripts, args.slides)
    if args.service_results:
        questions = service_questions(read_jsonl(args.questions), args.service_results, args.service_export, corpus,
                                      args.skip_ambiguous)
    else:
        questions = select_questions(read_jsonl(args.questions), args.label, args.limit)
    requests, index = [], {}
    for n, q in enumerate(questions):
        evidence = evidence_items(q, corpus)
        info = {"lecture_id": q["lecture_id"], "label": q["label"], "evidence": evidence}
        if any(p.evidence_format == "v3" for p in prompts):
            info["evidence_v3"] = evidence_items_v3(evidence, corpus)
        index[q["eval_question_id"]] = info
        for p in prompts:
            ev = [AnswerEvidence(e["source_type"], e["label"], e["text"], e["before"], e["after"], e.get("part", ""))
                  for e in evidence_for(info, p.version)]
            requests.append({"custom_id": custom_id(p.version, n), "params": {
                "model": args.model, "max_tokens": MAX_TOKENS, "system": p.system, "output_config": OUTPUT_CONFIG,
                "messages": [{"role": "user", "content": p.build(q["question_text"], ev)}]}})
    out = args.out_dir
    write_jsonl(out / "requests.jsonl", requests)
    lectures = {q["lecture_id"] for q in questions}
    # faithfulness.py가 읽는 근거 파일(발화 폴더 · 교안 파일): 이 질문들의 강의만
    write_jsonl(out / "corpus" / "transcript" / "transcript.jsonl",
                ({"lecture_id": c["lecture_id"], "seq": c["chunk_index"], "start_ms": c["start_ms"], "text": c["text"]}
                 for c in corpus.by_id.values() if c["source_type"] == "TRANSCRIPT" and c["lecture_id"] in lectures))
    write_jsonl(out / "corpus" / "slides.jsonl",
                ({"lecture_id": c["lecture_id"], "page_no": c["page_no"], "chunk_index": c["chunk_index"],
                  "text": c["text"]}
                 for c in corpus.by_id.values() if c["source_type"] == "DOCUMENT" and c["lecture_id"] in lectures))
    chars = sum(len(r["params"]["system"]) + len(r["params"]["messages"][0]["content"]) for r in requests)
    meta = {"model": args.model, "versions": [p.version for p in prompts], "max_tokens": MAX_TOKENS,
            "output_config": OUTPUT_CONFIG, "questions_file": str(args.questions), "label": args.label,
            "limit": args.limit, "requests": len(requests), "prompt_chars": chars, "index": index}
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(f"질문 {len(questions)} × 버전 {len(prompts)} = 요청 {len(requests)} (프롬프트 {chars:,}자) -> {out}"
          " (아직 API 호출 없음)")


def cmd_submit(args: argparse.Namespace) -> None:
    import anthropic

    meta_path = args.out_dir / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("batch_id"):
        raise SystemExit(f"이미 제출함: {meta['batch_id']} (다시 내려면 meta.json의 batch_id를 지운다)")
    requests = read_jsonl(args.out_dir / "requests.jsonl")
    batch = anthropic.Anthropic().messages.batches.create(requests=requests)
    meta["batch_id"] = batch.id
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(f"batch {batch.id}: {batch.processing_status}, requests {len(requests)}")


def summarize(meta: dict, results: dict[str, dict]) -> dict:
    """결과 → 버전별 results.jsonl 행 · 집계. results: custom_id → {text, stop_reason, input_tokens, output_tokens}."""
    out: dict = {"rows": {}, "summary": {}}
    for version in meta["versions"]:
        rows, counts, rates = [], {}, []
        tokens = [0, 0]
        for n, (qid, info) in enumerate(meta["index"].items()):
            r = results.get(custom_id(version, n)) or {"text": None, "stop_reason": "missing"}
            tokens[0] += r.get("input_tokens") or 0
            tokens[1] += r.get("output_tokens") or 0
            res = postprocess(r["text"], r["stop_reason"], evidence_for(info, version))
            key = res["outcome"] if res["outcome"] == "AI_ANSWERED" else res["reason"]
            counts[key] = counts.get(key, 0) + 1
            if res["outcome"] == "AI_ANSWERED":
                rates.append(sentence_citation_rate(res["answer"]))
            rows.append({"eval_question_id": qid, "lecture_id": info["lecture_id"], "label": info["label"],
                         "prompt_version": version, "raw": r["text"], **res})
        n = len(meta["index"])
        cost = (tokens[0] * PRICE_PER_MTOK[0] + tokens[1] * PRICE_PER_MTOK[1]) / 1_000_000 / 2   # 배치 절반
        out["rows"][version] = rows
        out["summary"][version] = {
            "questions": n, "counts": counts,
            "answered_rate": round(counts.get("AI_ANSWERED", 0) / n, 4) if n else None,
            "sentence_citation_rate": round(sum(rates) / len(rates), 4) if rates else None,
            "input_tokens": tokens[0], "output_tokens": tokens[1], "cost_usd_batch": round(cost, 4)}
    return out


def cmd_collect(args: argparse.Namespace) -> None:
    import anthropic

    meta = json.loads((args.out_dir / "meta.json").read_text(encoding="utf-8"))
    client = anthropic.Anthropic()
    batch = client.messages.batches.retrieve(meta["batch_id"])
    if batch.processing_status != "ended":
        print(f"batch {batch.id}: {batch.processing_status}, processing {batch.request_counts.processing}")
        return
    results: dict[str, dict] = {}
    for item in client.messages.batches.results(batch.id):
        if item.result.type == "succeeded":
            m = item.result.message
            results[item.custom_id] = {"text": "".join(b.text for b in m.content if b.type == "text"),
                                       "stop_reason": m.stop_reason, "input_tokens": m.usage.input_tokens,
                                       "output_tokens": m.usage.output_tokens}
        else:
            results[item.custom_id] = {"text": None, "stop_reason": item.result.type}
    out = summarize(meta, results)
    for version, rows in out["rows"].items():
        write_jsonl(args.out_dir / version / "results.jsonl", rows)
    (args.out_dir / "summary.json").write_text(json.dumps(out["summary"], ensure_ascii=False, indent=1),
                                               encoding="utf-8")
    print(json.dumps(out["summary"], ensure_ascii=False, indent=1))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="요청 파일 · 근거 파일만 만든다(비용 없음)")
    p.add_argument("--questions", required=True, type=Path, help="validation.jsonl · test.jsonl")
    p.add_argument("--transcripts", required=True, type=Path, nargs="+",
                   help="발화 조각 JSONL 폴더 · 파일(evidence_id · start_ms)")
    p.add_argument("--slides", required=True, type=Path, nargs="+",
                   help="교안 조각 JSONL 폴더 · 파일(source_key · page_no)")
    p.add_argument("--service-results", type=Path,
                   help="서비스 측정 results.jsonl: 답변 생성까지 간 질문, 서비스가 넘긴 근거로(--service-export 필요)")
    p.add_argument("--service-export", type=Path, help="백엔드 내보내기 폴더(decisions.jsonl · chunks.jsonl)")
    p.add_argument("--skip-ambiguous", action="store_true",
                   help="같은 글 조각이 여럿이라 위치를 못 정하는 질문은 멈추지 않고 뺀다(뺀 개수 출력)")
    p.add_argument("--versions", default="answer-v1,answer-v2")
    p.add_argument("--label", default="ANSWERABLE")
    p.add_argument("--limit", type=int, help="고정 시드로 N개만")
    p.add_argument("--model", default=LLM_MODEL)
    p.add_argument("--out-dir", required=True, type=Path)
    p.set_defaults(func=cmd_prepare)
    for name, func, help_text in (("submit", cmd_submit, "배치 제출(비용 발생)"),
                                  ("collect", cmd_collect, "배치 결과 → 버전별 results.jsonl · summary.json")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--out-dir", required=True, type=Path)
        p.set_defaults(func=func)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
