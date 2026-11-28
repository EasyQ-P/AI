"""검증셋 정답 근거 표시(합성 원본 + 사람 확인)와 최종 validation.jsonl(설계서 3.3.3 평가 필드).

정답 근거 방식(11-28 ai-1 결정): 질문을 만든 조각(합성 원본)을 정답 근거로 미리 표시하고,
ai-1이 답변 가능 질문의 후보 20개를 보며 빠진 정답 근거를 더하거나 틀린 표시를 지운다.
설계 3.3.4의 "Sonnet 표시 + 1인 확인"과 다르다(Sonnet 대신 합성 원본으로 미리 표시).

- sheet: 검수 반영본(val_review.py apply 결과) → 정답 근거 확인표(엑셀, 답변 가능 질문 × 후보 20행).
  '정답' 칸에 합성 원본(지금 gold_evidence_ids)은 O로 미리 채운다. 사람은 O를 더하거나 지운다.
- final: 검수 반영본 + (채운 확인표) → 3.3.3 평가 필드 validation.jsonl + final_meta.json.
  candidates를 ID에서 객체(evidence_id · evidence_type · evidence_text · page_no · start_ms · end_ms · rank)로,
  gold_evidence_ids = 확인표의 O(확인표를 안 주면 지금 값 중 후보 안에 있는 것), gold_in_candidates를 채우고,
  question_lang · has_english_term을 질문 원본(val-480 pairs)에서 가져온다.
  설계에 없는 synth_evidence_* · retrieval_config_version은 뺀다(검색 설정 버전은 7.4.2 등록 요청에 준다).

후보 본문: 발화는 한국어 변환본(합성 배치 output.jsonl의 ko_text, 검색 때 쓴 것과 같음),
교안은 slides-v4 영어 원문(A안, 11-28 ai-2 회신). MIT OCW 발화는 시각이 없어 start_ms · end_ms는 null(3.3.3).

사용:
    uv run python scripts/data/val_gold.py sheet --val data/interim/review/val-480/rc-v1/validation.jsonl \
        --out data/interim/review/val-480/gold.xlsx
    uv run python scripts/data/val_gold.py final --val data/interim/review/val-480/rc-v1/validation.jsonl \
        --gold-xlsx data/interim/review/val-480/gold.xlsx --out data/interim/review/val-480/final
"""

import argparse
import datetime as dt
import json
from collections import Counter
from pathlib import Path

SYNTH = Path("data/interim/synth/val-6.0001-v3_1")
DEFAULT_TRANSCRIPTS = SYNTH / "output.jsonl"
DEFAULT_PAIRS = SYNTH / "val-480" / "pairs.jsonl"
DEFAULT_SLIDES = Path("data/interim/mit_ocw/slides-v4/6.0001_F16.jsonl")
N_CANDIDATES = 20
SHEET = "정답 근거"
GOLD_MARK = "O"

# 3.3.3 표 3.10 순서
EVAL_FIELDS = [
    "eval_question_id", "course_id", "lecture_id", "question_text", "candidates", "label", "target",
    "gold_evidence_ids", "gold_in_candidates", "label_source", "label_reviewer1", "label_reviewer2",
    "source", "question_source", "split", "dataset_version", "question_lang", "question_type", "has_english_term",
]
SHEET_COLUMNS = [  # (머리글, 너비)
    ("번호", 6), ("eval_question_id", 14), ("질문", 40), ("참고(answer_hint)", 30), ("순위", 6), ("종류", 7),
    ("쪽", 5), ("근거 본문", 90), ("정답", 7), ("합성 원본", 9), ("메모", 25), ("evidence_id", 14),
]
GUIDE = [
    "검증셋 정답 근거 확인 (6.0001, 답변 가능 질문만, 질문마다 검색 후보 20행)",
    "",
    "[정답] 이 근거 하나로 질문에 답할 수 있으면 O.",
    "  · 후보 20개 중 답이 든 것을 전부 O로 둔다(설계 3.3.3 gold_evidence_ids).",
    "  · 질문을 만든 조각(합성 원본 = 예)에는 O를 미리 채웠다. 답이 없으면 O를 지운다.",
    "  · 판단 기준은 라벨 검수와 같다: 답이 그대로 있거나 근거 속 사실만으로 한 단계 만에 답이 나오면 O.",
    "  · 일부만 답하거나 상식 · 다른 조각이 더 있어야 하면 O가 아니다.",
    "  · 질문 하나에 O가 하나도 없으면 '답이 든 조각이 후보에 없음'(gold_in_candidates = false)으로 들어간다.",
    "[참고(answer_hint)] 질문을 합성할 때 LLM이 적은 근거 한 줄. 맞는지는 직접 확인한다.",
    "[근거 본문] 발화는 한국어 변환본, 교안은 영어 원문(A안).",
    "",
    "다 채우면: uv run python scripts/data/val_gold.py final --gold-xlsx <이 파일> ...",
]


def read_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def load_evidence(transcripts: Path, slides: Path) -> dict[str, dict]:
    """evidence_id → {evidence_type, evidence_text, page_no}."""
    ev: dict[str, dict] = {}
    for r in read_jsonl(transcripts):
        if r.get("ko_text"):
            ev[r["evidence_id"]] = {"evidence_type": "TRANSCRIPT", "evidence_text": r["ko_text"], "page_no": None}
    for r in read_jsonl(slides):
        if r["source_key"] in ev:
            raise ValueError(f"근거 ID 중복: {r['source_key']}")
        ev[r["source_key"]] = {"evidence_type": "DOCUMENT", "evidence_text": r["text"], "page_no": r["page_no"]}
    return ev


def candidate_objects(ids: list[str], ev: dict[str, dict]) -> list[dict]:
    if missing := [i for i in ids if i not in ev]:
        raise ValueError(f"후보 본문을 찾지 못함 {len(missing)}개: {missing[:5]}")
    return [{"evidence_id": i, **ev[i], "start_ms": None, "end_ms": None, "rank": k} for k, i in enumerate(ids, 1)]


def check_candidates(val: list[dict]) -> None:
    for r in val:
        c = r["candidates"]
        if not c or not isinstance(c[0], str):
            raise ValueError(f"{r['eval_question_id']}: candidates가 ID 목록이 아님(이미 최종본인지 확인)")
        if len(c) > N_CANDIDATES or len(set(c)) != len(c):
            raise ValueError(f"{r['eval_question_id']}: 후보 {len(c)}개 또는 중복")


# ---------------------------------------------------------------- 확인표

def sheet_rows(val: list[dict], ev: dict[str, dict], hints: dict[str, str]) -> list[list]:
    rows, n = [], 0
    for r in val:
        if r["label"] != "ANSWERABLE":
            continue
        n += 1
        gold = set(r["gold_evidence_ids"])
        for c in candidate_objects(r["candidates"], ev):
            is_gold = c["evidence_id"] in gold
            rows.append([
                n, r["eval_question_id"], r["question_text"], hints.get(r["eval_question_id"], ""), c["rank"],
                "발화" if c["evidence_type"] == "TRANSCRIPT" else "교안", c["page_no"], c["evidence_text"],
                GOLD_MARK if is_gold else None, "예" if is_gold else None, None, c["evidence_id"],
            ])
    return rows


def write_sheet(path: Path, rows: list[list]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    if path.exists():
        raise FileExistsError(f"{path}가 이미 있음(사람이 채운 파일일 수 있어 덮어쓰지 않는다)")
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ws.append([h for h, _ in SHEET_COLUMNS])
    for col, (_, width) in enumerate(SHEET_COLUMNS, 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = width
        ws.cell(1, col).font = Font(bold=True)
    fill = PatternFill("solid", fgColor="FFF2CC")
    band = PatternFill("solid", fgColor="F2F2F2")
    gold_col = [h for h, _ in SHEET_COLUMNS].index("정답") + 1
    memo_col = [h for h, _ in SHEET_COLUMNS].index("메모") + 1
    for row in rows:
        ws.append(row)
        i = ws.max_row
        for col in range(1, len(SHEET_COLUMNS) + 1):
            cell = ws.cell(i, col)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if col in (gold_col, memo_col):
                cell.fill = fill
            elif row[0] % 2 == 0:
                cell.fill = band  # 질문마다 줄무늬
    dv = DataValidation(type="list", formula1=f'"{GOLD_MARK}"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{ws.cell(2, gold_col).column_letter}2:{ws.cell(2, gold_col).column_letter}{ws.max_row}")
    ws.freeze_panes = "E2"
    ws.auto_filter.ref = ws.dimensions
    guide = wb.create_sheet("안내")
    for line in GUIDE:
        guide.append([line])
    guide.column_dimensions["A"].width = 120
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def read_gold_sheet(path: Path) -> dict[str, list[str]]:
    """채운 확인표 → {eval_question_id: [정답 evidence_id, ...]}(O 표시만, 후보 순위 순)."""
    from openpyxl import load_workbook

    ws = load_workbook(path, read_only=True, data_only=True)[SHEET]
    it = ws.iter_rows(values_only=True)
    head = [None if h is None else str(h).strip() for h in next(it)]
    idx = {h: head.index(h) for h in ("eval_question_id", "순위", "정답", "evidence_id")}
    gold: dict[str, list[tuple[int, str]]] = {}
    bad = []
    for vals in it:
        qid = vals[idx["eval_question_id"]]
        if not qid:
            continue
        mark = "" if vals[idx["정답"]] is None else str(vals[idx["정답"]]).strip().upper()
        if mark not in ("", GOLD_MARK):
            bad.append(f"{qid} 순위 {vals[idx['순위']]}: 정답 칸 '{vals[idx['정답']]}'")
        lst = gold.setdefault(str(qid), [])
        if mark == GOLD_MARK:
            lst.append((int(vals[idx["순위"]]), str(vals[idx["evidence_id"]])))
    if bad:
        raise ValueError("확인표 확인 필요:\n" + "\n".join(bad))
    return {q: [e for _, e in sorted(v)] for q, v in gold.items()}


# ---------------------------------------------------------------- 최종본

def finalize(val: list[dict], ev: dict[str, dict], pairs: dict[str, dict],
             gold_sheet: dict[str, list[str]] | None) -> tuple[list[dict], dict]:
    answerable = {r["eval_question_id"] for r in val if r["label"] == "ANSWERABLE"}
    if gold_sheet is not None:
        if missing := sorted(answerable - set(gold_sheet)):
            raise ValueError(f"확인표에 없는 답변 가능 질문 {len(missing)}개: {missing[:5]}")
        if extra := sorted(set(gold_sheet) - answerable):
            raise ValueError(f"답변 가능이 아닌 질문이 확인표에 있음 {len(extra)}개: {extra[:5]}")
    out, changed = [], Counter()
    for r in val:
        qid = r["eval_question_id"]
        p = pairs.get(qid)
        if p is None:
            raise ValueError(f"질문 원본(pairs)에 없음: {qid}")
        if p["question_text"] != r["question_text"]:
            raise ValueError(f"질문 원본과 문장이 다름: {qid}")
        cands = candidate_objects(r["candidates"], ev)
        in_cands = {c["evidence_id"] for c in cands}
        if r["label"] == "ANSWERABLE":
            gold = gold_sheet[qid] if gold_sheet is not None else [g for g in r["gold_evidence_ids"] if g in in_cands]
            if not set(gold) <= in_cands:
                raise ValueError(f"{qid}: 정답 근거가 후보 밖에 있음")
            before = set(r["gold_evidence_ids"])
            if set(gold) != before:
                changed["added"] += len(set(gold) - before)
                changed["removed"] += len(before - set(gold))
                changed["questions"] += 1
        else:
            gold = []
        row = {**r, "candidates": cands, "gold_evidence_ids": gold, "gold_in_candidates": bool(gold),
               "question_lang": p["question_lang"], "has_english_term": p["has_english_term"]}
        out.append({f: row.get(f) for f in EVAL_FIELDS})

    ans = [r for r in out if r["label"] == "ANSWERABLE"]
    meta = {
        "rows": len(out),
        "by_label": dict(sorted(Counter(r["label"] for r in out).items())),
        "escalate": len(out) - len(ans),
        "gold_source": "sheet" if gold_sheet is not None else "synth_only(미확인)",
        "answerable_gold_in_candidates": sum(r["gold_in_candidates"] for r in ans),
        "answerable_without_gold": [r["eval_question_id"] for r in ans if not r["gold_in_candidates"]],
        "gold_per_question": dict(sorted(Counter(len(r["gold_evidence_ids"]) for r in ans).items())),
        "gold_changes_vs_synth": {k: v for k, v in changed.items() if v},
        "label_source": dict(Counter(r["label_source"] for r in out)),
        "question_lang": dict(Counter(r["question_lang"] for r in out)),
        "has_english_term": dict(Counter(str(r["has_english_term"]) for r in out)),
        "candidate_types": dict(Counter(c["evidence_type"] for r in out for c in r["candidates"])),
    }
    return out, meta


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sheet", "final"):
        p = sub.add_parser(name)
        p.add_argument("--val", type=Path, required=True, help="val_review.py apply 결과 validation.jsonl")
        p.add_argument("--transcripts", type=Path, default=DEFAULT_TRANSCRIPTS)
        p.add_argument("--slides", type=Path, default=DEFAULT_SLIDES)
        p.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS)
        p.add_argument("--out", type=Path, required=True)
        if name == "final":
            p.add_argument("--gold-xlsx", type=Path, default=None, help="채운 확인표(없으면 합성 원본만, 임시본)")
    args = ap.parse_args()

    val = read_jsonl(args.val)
    check_candidates(val)
    ev = load_evidence(args.transcripts, args.slides)
    pairs = {p["pair_id"]: p for p in read_jsonl(args.pairs)}

    if args.cmd == "sheet":
        rows = sheet_rows(val, ev, {k: p.get("answer_hint") or "" for k, p in pairs.items()})
        write_sheet(args.out, rows)
        n_q, n_o = len({r[1] for r in rows}), sum(r[8] == GOLD_MARK for r in rows)
        print(f"{args.out}: 질문 {n_q}개 · {len(rows)}행, 미리 O {n_o}")
        return

    gold = read_gold_sheet(args.gold_xlsx) if args.gold_xlsx else None
    out, meta = finalize(val, ev, pairs, gold)
    meta = {"created": dt.date.today().isoformat(), "val": str(args.val),
            "gold_xlsx": str(args.gold_xlsx) if args.gold_xlsx else None, **meta}
    write_jsonl(args.out / "validation.jsonl", out)
    with open(args.out / "final_meta.json", "w", encoding="utf-8", newline="\n") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
