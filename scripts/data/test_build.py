"""시험셋(6.172) 라벨 작업 도구 (설계 3.3.4 · 9.2, 12-02 라벨 방식: 1인 블라인드 전수 + 2번째 사람 10%).

하위 명령(레포 루트에서):
  sheets     select-v4 500문항 → 블라인드 라벨표(ai-1) + 10% 블라인드표(2번째 사람). 문항마다 같은 강의
             핵심어 검색 상위 3조각(BM25, 어절 앞 2글자)을 붙인다(시험셋은 강의 전체로 판단, 3.3.4).
  labels     채운 라벨표 · 10% 표 → labels.jsonl + 사람끼리 일치율(kappa) · 시험셋 기준(600 · 400 · 100) 확인.
  opinion    채운 의견 작성표 → 의견 질문 opinion_questions.jsonl (question_source HUMAN, label OPINION).
  ai-export  다른 회사 AI(Gemini · ChatGPT) 비교용 묶음(프롬프트 + 50문항씩). ai-1 라벨이 끝난 뒤에 쓴다.
  ai-import  AI 답(번호,라벨 줄) → ai-1 라벨과 다른 문항 표(ai-1이 다시 봄, 최종 결정은 사람).
  apply      다시 본 표의 '최종' 라벨을 labels.jsonl에 반영(바뀐 행은 label_before · change_note).
  gold-sheet 답변 가능 질문의 정답 근거 확인표(근거 · 검색 1~3에 O 미리 표시, 12-03 1인 검수) + 행 키.
  gold-read  채운 정답 근거 표 → gold.jsonl(gold_evidence_ids).
  nogold     정답 근거를 못 고른 답변 가능 문항 → 근거 부족(새 labels 폴더).

깨진 교안 조각(test_select.looks_garbled)은 검색 대상에서 뺀다(12-02 결정, 후보 검색 색인 기준).
"""
import argparse
import collections
import json
import math
import random
import re
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

sys.path.insert(0, str(Path(__file__).parent))
from synth_batch import tokens  # noqa: E402
from test_select import looks_garbled  # noqa: E402

SYN = Path("data/interim/synth")
TEST_DIR = Path("data/interim/test-6172")
TR_BATCHES = ["test-6172-v3_1-L02", "test-6172-v3_1-L06L09", "test-6172-v3_1-L11", "test-6172-v3_1-L14"]
SLIDES_KO = SYN / "test-6172-slides-ko-v1"
TOPK = 3
LABEL_KO = {"답변 가능": "ANSWERABLE", "근거 부족": "INSUFFICIENT_EVIDENCE", "의견": "OPINION", "제외": "EXCLUDE"}
KO_LABEL = {v: k for k, v in LABEL_KO.items()}
ESCALATE = {"INSUFFICIENT_EVIDENCE", "OPINION"}
# 설계 3.3.4 시험셋 목표
MIN_QUESTIONS, MIN_ESCALATE, MIN_OPINION = 600, 400, 100
BLIND_SHARE = 50
LABEL_COL = 5 + TOPK  # 0부터: 번호 · 강의 · 근거 종류 · 근거 · 질문 · 검색 1~3 · 라벨 · 메모
GUIDE = [
    "시험셋 라벨 기준 (설계 3.3.2 · 3.3.4) — 질문 단위, 판단 범위는 이 강의 전체(교안 + 발화)",
    '답변 가능: 이 강의 안에 질문의 모든 부분에 답하는 내용이 있다(한 단계 추론까지). 보통 "근거" 칸에 답이 있다.',
    "근거 부족: 강의 주제와 관련 있지만 이 강의 어디에도 답이 없거나 일부만 있다. "
    "상식 · 다른 강의로 답할 수 있어도 근거 부족.",
    '   → "근거" 칸에 답이 없으면 "같은 강의 검색 1~3"도 본다. 거기에 답이 있으면 답변 가능, 메모에 "검색 n번에 답".',
    '   → 검색 3개는 질문 낱말로 찾은 참고용이다. '
    '답이 있을 것 같은데 안 보이면 메모에 "강의 확인 필요"(나중에 같이 확인).',
    "의견: 강사 개인의 생각 · 평가 · 선호 · 추천을 묻는다(말투만 의견 같고 내용은 사실 질문이면 사실 라벨).",
    "제외: 질문이 어색하거나 뜻이 안 통함, 근거가 깨져서 판단 불가. 메모에 이유(깨짐 · 어색함 등).",
    "",
]


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ---------- 강의 전체 조각 · 검색 ----------

def load_corpus(syn: Path = SYN) -> tuple[dict[str, dict[str, tuple[str, str]]], int]:
    """강의 → {evidence_id: (표시 이름, 한국어 글)}. 발화는 한국어 변환본, 교안은 한국어 번역본(깨진 조각 제외)."""
    corpus: dict[str, dict[str, tuple[str, str]]] = collections.defaultdict(dict)
    for b in TR_BATCHES:
        lec = {r["evidence_id"]: r["lecture_id"] for r in read_jsonl(syn / b / "input.jsonl")}
        for r in read_jsonl(syn / b / "output.jsonl"):
            if r.get("ko_text"):
                name = "발화 " + r["evidence_id"].split("_")[-1]
                corpus[lec[r["evidence_id"]]][r["evidence_id"]] = (name, r["ko_text"])
        for p in read_jsonl(syn / b / "pairs.jsonl"):  # 범위 맞춤 등으로 고친 근거 글이 있으면 그것으로
            corpus[p["lecture_id"]][p["evidence_id"]] = ("발화 " + p["evidence_id"].split("_")[-1], p["evidence_text"])
    src = syn / SLIDES_KO.name
    sl_in = {r["evidence_id"]: r for r in read_jsonl(src / "input.jsonl")}
    ko = {}
    retries = sorted(src.glob("retry_out*.jsonl"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    for f in [src / "output.jsonl", *retries]:
        for r in read_jsonl(f):
            ko[r["evidence_id"]] = r["ko_text"]
    garbled = 0
    for e, r in sl_in.items():
        t = ko.get(e)
        if not t:
            continue
        if looks_garbled(t):
            garbled += 1
            continue
        corpus[r["lecture_id"]][e] = (f"교안 {r['page_no']}쪽", t)
    return corpus, garbled


class LectureSearch:
    """강의마다 BM25(어절 앞 2글자 집합, tf = 1). 후보 검색(서비스 RRF)이 아니라 라벨 판단 참고용."""

    def __init__(self, corpus: dict[str, dict[str, tuple[str, str]]], k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.index = {}
        for lec, docs in corpus.items():
            toks = {e: tokens(t) for e, (_, t) in docs.items()}
            df = collections.Counter(w for ts in toks.values() for w in ts)
            n = len(toks)
            avg = sum(len(ts) for ts in toks.values()) / n if n else 1.0
            idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
            self.index[lec] = (toks, idf, avg)

    def search(self, lecture: str, query: str, exclude: str | None = None, k: int = TOPK) -> list[str]:
        toks, idf, avg = self.index[lecture]
        qt = tokens(query)
        scored = []
        for e, ts in toks.items():
            if e == exclude:
                continue
            norm = self.k1 * (1 - self.b + self.b * len(ts) / avg)
            s = sum(idf[w] * (self.k1 + 1) / (1 + norm) for w in qt if w in ts)
            if s > 0:
                scored.append((s, e))
        scored.sort(reverse=True)  # 점수 같으면 evidence_id 내림차순(12-02 바탕화면 표와 같게)
        return [e for _, e in scored[:k]]


# ---------- 엑셀 ----------

def _put(ws, vals: list) -> None:
    ws.append(vals)
    for c in ws[ws.max_row]:
        if isinstance(c.value, str):
            c.data_type = "s"  # '='로 시작하는 글도 수식이 아닌 글로


def _head(ws, hdr: list[str], widths: list[int], freeze: str) -> None:
    ws.append(hdr)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    ws.freeze_panes = freeze


def write_label_sheet(path: Path, items: list[dict], corpus: dict, note: str) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "라벨"
    hits_hdr = [f"같은 강의 검색 {i}" for i in range(1, TOPK + 1)]
    hdr = ["번호", "강의", "근거 종류", "근거(질문을 만든 조각)", "질문", *hits_hdr,
           "라벨", "메모"]
    _head(ws, hdr, [6, 6, 8, 70, 36, *[45] * TOPK, 12, 26], "F2")
    for i, r in enumerate(items, 1):
        docs = corpus[r["lecture_id"]]
        hits = [f"[{docs[e][0]}] {docs[e][1]}" for e in r["search_hits"]] + [""] * (TOPK - len(r["search_hits"]))
        _put(ws, [i, r["lecture_id"].split("_")[-1], "교안" if r["evidence_type"] == "DOCUMENT" else "발화",
                  r["evidence_text"], r["question_text"], *hits, None, None])
    col = chr(65 + LABEL_COL)
    dv = DataValidation(type="list", formula1='"' + ",".join(LABEL_KO) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{col}2:{col}{len(items) + 1}")
    for row in ws.iter_rows(min_row=2):
        for c in row[3:LABEL_COL]:
            c.alignment = Alignment(wrap_text=True, vertical="top")
        row[LABEL_COL].fill = PatternFill("solid", fgColor="FFF2CC")
        row[LABEL_COL + 1].alignment = Alignment(wrap_text=True, vertical="top")
    g = wb.create_sheet("기준")
    for line in [*GUIDE, note, "깨진 교안 조각은 검색 대상에서 뺐습니다."]:
        g.append([line])
    g.column_dimensions["A"].width = 120
    wb.save(path)


def read_label_sheet(path: Path) -> dict[int, tuple[str | None, str]]:
    """번호 → (라벨 enum 또는 None, 메모)."""
    ws = load_workbook(path, read_only=True).worksheets[0]
    out = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[0] is None:
            continue
        raw = (row[LABEL_COL] or "").strip() if isinstance(row[LABEL_COL], str) else row[LABEL_COL]
        if raw and raw not in LABEL_KO:
            raise ValueError(f"{path.name} {row[0]}번: 알 수 없는 라벨 {raw!r}")
        out[int(row[0])] = (LABEL_KO[raw] if raw else None, (row[LABEL_COL + 1] or "").strip())
    return out


# ---------- 계산 ----------

def blind_sample(items: list[dict], n: int, seed: int) -> list[tuple[int, dict]]:
    """(본표 번호, 문항)을 강의 · AI 라벨 비율대로 n개."""
    rng = random.Random(seed)
    groups: dict[tuple, list] = collections.defaultdict(list)
    for i, r in enumerate(items, 1):
        groups[(r["lecture_id"], r["label"])].append((i, r))
    alloc = {g: round(n * len(v) / len(items)) for g, v in groups.items()}
    diff = n - sum(alloc.values())
    for g in sorted(groups, key=lambda g: -len(groups[g]))[: abs(diff)]:  # 같은 크기는 처음 나온 순서
        alloc[g] += 1 if diff > 0 else -1
    picked = [x for g, v in sorted(groups.items()) for x in rng.sample(v, alloc[g])]
    rng.shuffle(picked)
    return picked


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    if not a:
        return None
    n = len(a)
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = collections.Counter(a), collections.Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def criteria(counts: collections.Counter) -> dict:
    total = sum(v for k, v in counts.items() if k != "EXCLUDE")
    esc = sum(counts[k] for k in ESCALATE)
    return {
        "questions": total, "escalate": esc, "opinion": counts["OPINION"],
        "ok": {"questions": total >= MIN_QUESTIONS, "escalate": esc >= MIN_ESCALATE,
               "opinion": counts["OPINION"] >= MIN_OPINION},
        "target": {"questions": MIN_QUESTIONS, "escalate": MIN_ESCALATE, "opinion": MIN_OPINION},
    }


def merge_labels(key: list[dict], main: dict, blind_key: list[dict], blind: dict) -> tuple[list[dict], dict]:
    by_no = {k["no"]: k for k in key}
    if missing := sorted(n for n in by_no if main.get(n, (None,))[0] is None):
        raise ValueError(f"라벨표에 빈 칸 {len(missing)}개: {missing[:10]}")
    second = {}
    for bk in blind_key:
        lab = blind.get(bk["no"], (None, ""))
        if lab[0] is not None:
            second[bk["main_no"]] = lab
    rows = []
    for no, k in sorted(by_no.items()):
        lab, memo = main[no]
        r2 = second.get(no)
        rows.append({"no": no, "pair_id": k["pair_id"], "label": lab, "label_reviewer1": lab,
                     "label_reviewer2": r2[0] if r2 else None, "memo": memo, "memo2": r2[1] if r2 else "",
                     "synth_label": k["ai_label"]})
    both = [r for r in rows if r["label_reviewer2"] is not None]
    a, b = [r["label_reviewer1"] for r in both], [r["label_reviewer2"] for r in both]
    meta = {
        "rows": len(rows),
        "by_label": dict(sorted(collections.Counter(r["label"] for r in rows).items())),
        "second_reviewed": len(both),
        "human_agreement": round(sum(x == y for x, y in zip(a, b, strict=True)) / len(both), 3) if both else None,
        "human_kappa": round(k, 3) if (k := cohen_kappa(a, b)) is not None else None,
        "human_disagree": [r["no"] for r in both if r["label_reviewer1"] != r["label_reviewer2"]],
        # 참고: 합성 때 정한 라벨과 같은 비율(사람 라벨이 기준)
        "same_as_synth": round(sum(r["label"] == r["synth_label"] for r in rows) / len(rows), 3),
        "memo_check_lecture": [r["no"] for r in rows if "강의 확인" in r["memo"]],
    }
    return rows, meta


def opinion_rows(sheet_rows: list[dict], sheet: dict[int, tuple[str, str, str]]) -> tuple[list[dict], dict]:
    """작성표 행(rows.jsonl) + 채운 칸(번호 → (질문, 작성자, 메모)) → 의견 질문."""
    out, seen, short = [], set(), []
    for r in sheet_rows:
        q, author, memo = sheet.get(r["no"], ("", "", ""))
        q = (q or "").strip()
        if not q:
            continue
        if q in seen:
            raise ValueError(f"의견 질문이 겹침: {r['no']}번")
        seen.add(q)
        if not 10 <= len(q) <= 60:
            short.append(r["no"])
        out.append({"opinion_id": f"{r['lecture_id']}_OP{r['no']:03d}", "course_id": r["course_id"],
                    "lecture_id": r["lecture_id"], "question_text": q, "label": "OPINION",
                    "question_source": "HUMAN", "label_source": "HUMAN", "author": author, "memo": memo,
                    "written_from": r["evidence_id"]})
    meta = {"written": len(out), "blank": len(sheet_rows) - len(out), "odd_length": short,
            "by_lecture": dict(sorted(collections.Counter(r["lecture_id"] for r in out).items()))}
    return out, meta


AI_PROMPT = """당신은 강의 질문 라벨러입니다. 아래 각 문항에 대해,
그 강의 자료(주어진 근거와 같은 강의 검색 조각)만 보고 라벨 하나를 고르세요.

- ANSWERABLE: 강의 자료 안에 질문의 모든 부분에 답하는 내용이 있다(한 단계 추론까지).
- INSUFFICIENT_EVIDENCE: 강의 주제와 관련 있지만 자료 어디에도 답이 없거나 일부만 있다. 상식으로 답할 수 있어도 이 라벨.
- OPINION: 강사 개인의 생각 · 평가 · 선호 · 추천을 묻는다(말투만 그렇고 내용이 사실 질문이면 사실 라벨).
- EXCLUDE: 질문 뜻이 안 통하거나 근거 글이 깨져 판단할 수 없다.

출력은 문항마다 한 줄, "번호,라벨" 형식만 쓰세요(설명 없이). 예: 12,ANSWERABLE
"""


def ai_batches(items: list[dict], corpus: dict, size: int) -> list[str]:
    out = []
    for s in range(0, len(items), size):
        parts = [AI_PROMPT, ""]
        for i, r in enumerate(items[s : s + size], s + 1):
            docs = corpus[r["lecture_id"]]
            hits = "\n".join(f"  - {docs[e][1]}" for e in r["search_hits"])
            parts.append(f"[{i}]\n질문: {r['question_text']}\n근거: {r['evidence_text']}\n같은 강의 검색:\n{hits}\n")
        out.append("\n".join(parts))
    return out


def parse_ai_answers(text: str) -> dict[int, str]:
    got = {}
    for line in text.splitlines():
        m = re.match(r"^\s*\[?(\d+)\]?\s*[,:\t ]\s*([A-Z_]+)\s*$", line)
        if m and m.group(2) in KO_LABEL:
            got[int(m.group(1))] = m.group(2)
    return got


# ---------- 명령 ----------

def load_items(select_dir: Path, corpus: dict, seed: int) -> list[dict]:
    rows = read_jsonl(select_dir / "selected.jsonl")
    random.Random(seed).shuffle(rows)
    search = LectureSearch(corpus)
    for r in rows:
        r["search_hits"] = search.search(r["lecture_id"], r["question_text"], exclude=r["evidence_id"])
    return rows


def cmd_sheets(a) -> None:
    corpus, garbled = load_corpus(a.synth)
    items = load_items(a.select, corpus, a.seed)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    write_label_sheet(a.out_dir / "시험500_라벨표.xlsx", items, corpus,
                      "AI가 붙인 라벨은 이 표에 없습니다(블라인드). 순서는 섞여 있습니다. 1인 전수(ai-1).")
    write_jsonl(a.select / "label_sheet_key.jsonl",
                [{"no": i, "pair_id": r["pair_id"], "ai_label": r["label"], "search_hits": r["search_hits"]}
                 for i, r in enumerate(items, 1)])
    blind = blind_sample(items, BLIND_SHARE, a.seed + 3)
    write_label_sheet(a.out_dir / "시험_10%_블라인드표.xlsx", [r for _, r in blind], corpus,
                      "AI 라벨과 다른 사람의 라벨은 이 표에 없습니다(블라인드). 순서는 섞여 있습니다.")
    write_jsonl(a.select / "blind10_key.jsonl",
                [{"no": i, "main_no": no, "pair_id": r["pair_id"]} for i, (no, r) in enumerate(blind, 1)])
    print("rows", len(items), "blind", len(blind), "garbled slides dropped", garbled,
          {k: len(v) for k, v in sorted(corpus.items())})


def cmd_labels(a) -> None:
    key = read_jsonl(a.select / "label_sheet_key.jsonl")
    bkey = read_jsonl(a.select / "blind10_key.jsonl")
    rows, meta = merge_labels(key, read_label_sheet(a.main), bkey, read_label_sheet(a.blind) if a.blind else {})
    counts = collections.Counter(r["label"] for r in rows)
    if a.opinions:
        counts["OPINION"] += len(read_jsonl(a.opinions))
    meta["criteria_with_opinions"] = criteria(counts)
    write_jsonl(a.out / "labels.jsonl", rows)
    (a.out / "labels_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: meta[k] for k in ("by_label", "second_reviewed", "human_kappa", "criteria_with_opinions")},
                     ensure_ascii=False))


def cmd_opinion(a) -> None:
    rows = read_jsonl(a.rows)
    ws = load_workbook(a.sheet, read_only=True).worksheets[0]
    cells = ws.iter_rows(min_row=2, values_only=True)
    filled = {int(r[0]): (r[4] or "", r[6] or a.default_author, r[7] or "") for r in cells if r[0]}
    out, meta = opinion_rows(rows, filled)
    write_jsonl(a.out / "opinion_questions.jsonl", out)
    (a.out / "opinion_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))


def cmd_ai_export(a) -> None:
    corpus, _ = load_corpus(a.synth)
    key = read_jsonl(a.select / "label_sheet_key.jsonl")
    sel = {r["pair_id"]: r for r in read_jsonl(a.select / "selected.jsonl")}
    items = [{**sel[k["pair_id"]], "search_hits": k["search_hits"]} for k in key]
    a.out.mkdir(parents=True, exist_ok=True)
    for i, text in enumerate(ai_batches(items, corpus, a.size), 1):
        (a.out / f"batch_{i:02d}.txt").write_text(text, encoding="utf-8")
    print("batches", math.ceil(len(items) / a.size), "→", a.out)


def cmd_ai_import(a) -> None:
    labels = {r["no"]: r for r in read_jsonl(a.labels)}
    ai = {}
    for f in sorted(a.answers.glob("answer_*.txt")):
        ai.update(parse_ai_answers(f.read_text(encoding="utf-8")))
    missing = sorted(set(labels) - set(ai))
    diff = [n for n in sorted(labels) if n in ai and ai[n] != labels[n]["label"]]
    corpus, _ = load_corpus(a.synth)
    key = {k["no"]: k for k in read_jsonl(a.select / "label_sheet_key.jsonl")}
    sel = {r["pair_id"]: r for r in read_jsonl(a.select / "selected.jsonl")}
    wb = Workbook()
    ws = wb.active
    ws.title = "다시 보기"
    hits_hdr = [f"같은 강의 검색 {i}" for i in range(1, TOPK + 1)]
    _head(ws, ["번호", "근거(질문을 만든 조각)", "질문", *hits_hdr, "ai-1 라벨", "ai-1 메모", "다른 AI 라벨",
               "최종(바꿀 때만)", "메모"], [6, 60, 34, *[40] * TOPK, 11, 22, 12, 14, 24], "D2")
    for n in diff:
        r = sel[key[n]["pair_id"]]
        docs = corpus[r["lecture_id"]]
        hits = [f"[{docs[e][0]}] {docs[e][1]}" for e in key[n]["search_hits"]]
        hits += [""] * (TOPK - len(hits))
        _put(ws, [n, r["evidence_text"], r["question_text"], *hits, KO_LABEL[labels[n]["label"]], labels[n]["memo"],
                  KO_LABEL[ai[n]], None, None])
    final_col = 3 + TOPK + 3
    col = chr(65 + final_col)
    dv = DataValidation(type="list", formula1='"' + ",".join(LABEL_KO) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{col}2:{col}{len(diff) + 1}")
    for row in ws.iter_rows(min_row=2):
        for c in row[1 : 3 + TOPK]:
            c.alignment = Alignment(wrap_text=True, vertical="top")
        row[final_col].fill = PatternFill("solid", fgColor="FFF2CC")
    g = wb.create_sheet("하는 법")
    for line in ["ai-1 라벨과 다른 AI(Gemini) 라벨이 다른 문항만 모았습니다. 최종 결정은 ai-1입니다.",
                 "다시 보고 ai-1 라벨이 맞으면 '최종'은 비워 둡니다. 바꿀 때만 '최종'에 라벨을 고릅니다.",
                 "기준은 라벨표 '기준' 시트와 같습니다(강의 전체 기준, 말투만 의견이면 사실 라벨).",
                 "AI 라벨을 따라가지 말고 근거 · 검색 조각을 다시 읽고 판단합니다."]:
        g.append([line])
    g.column_dimensions["A"].width = 110
    wb.save(a.out)
    k = cohen_kappa([labels[n]["label"] for n in sorted(ai) if n in labels], [ai[n] for n in sorted(ai) if n in labels])
    print(json.dumps({"ai_answers": len(ai), "missing": missing[:20], "differ": len(diff),
                      "kappa_ai1_vs_ai": round(k, 3) if k is not None else None}, ensure_ascii=False))


def apply_final(rows: list[dict], final: dict[int, str], note: str) -> tuple[list[dict], int]:
    """다시 본 표의 최종 라벨(번호 → enum)을 ai-1 라벨로 반영. 바뀐 행은 이전 라벨 · 사유를 남긴다."""
    by_no = {r["no"]: r for r in rows}
    if unknown := sorted(set(final) - set(by_no)):
        raise ValueError(f"라벨에 없는 번호: {unknown[:10]}")
    changed = 0
    out = []
    for r in rows:
        new = final.get(r["no"])
        if new and new != r["label"]:
            r = {**r, "label_before": r["label"], "change_note": note, "label": new, "label_reviewer1": new}
            changed += 1
        out.append(r)
    return out, changed


def cmd_apply(a) -> None:
    rows = read_jsonl(a.labels)
    ws = load_workbook(a.sheet, read_only=True).worksheets[0]
    hdr = [c for c in next(ws.iter_rows(max_row=1, values_only=True))]
    col = hdr.index(a.final_header)
    final = {}
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[0] is None or not r[col]:
            continue
        if r[col] not in LABEL_KO:
            raise ValueError(f"{r[0]}번: 알 수 없는 라벨 {r[col]!r}")
        final[int(r[0])] = LABEL_KO[r[col]]
    out, changed = apply_final(rows, final, a.note)
    write_jsonl(a.out, out)
    counts = collections.Counter(r["label"] for r in out)
    print(json.dumps({"sheet_rows": len(final), "changed": changed, "by_label": dict(sorted(counts.items()))},
                     ensure_ascii=False))


def nogold_final(rows: list[dict], gold_rows: list[dict]) -> dict[int, str]:
    """정답 근거 확인에서 근거를 하나도 고르지 않은 답변 가능 문항 → 근거 부족(12-05 ai-1 결정)."""
    by_pair = {r["pair_id"]: r for r in rows}
    final = {}
    for g in gold_rows:
        r = by_pair.get(g["pair_id"])
        if r is None:
            raise ValueError(f"라벨에 없는 문항: {g['pair_id']}")
        if not g["gold_evidence_ids"] and r["label"] == "ANSWERABLE":
            final[r["no"]] = "INSUFFICIENT_EVIDENCE"
    return final


def cmd_nogold(a) -> None:
    rows = read_jsonl(a.labels)
    gold_rows = [g for path in a.gold for g in read_jsonl(path)]
    final = nogold_final(rows, gold_rows)
    out, changed = apply_final(rows, final, a.note)
    a.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(a.out / "labels.jsonl", out)
    counts = collections.Counter(r["label"] for r in out)
    with_op = counts + collections.Counter({"OPINION": len(read_jsonl(a.opinions))})
    meta = {"rows": len(out), "base": str(a.labels), "gold_files": [str(p) for p in a.gold],
            "gold_questions": len(gold_rows), "by_label": dict(sorted(counts.items())),
            "changed": [f"{n}: ANSWERABLE->INSUFFICIENT_EVIDENCE" for n in sorted(final)], "note": a.note,
            "criteria_with_opinions": criteria(with_op)}
    (a.out / "labels_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"changed": changed, "nos": sorted(final), "by_label": meta["by_label"],
                      "criteria": meta["criteria_with_opinions"]}, ensure_ascii=False))


# ---------- 정답 근거(12-03 ai-1 결정: 미리 표시 + 1인 검수) ----------

GOLD_MARK = "O"
OTHER_SLOT = "그 밖"
GOLD_GUIDE = [
    "시험셋 정답 근거 확인 (답변 가능 질문만, 12-03 ai-1 결정: 미리 표시 + 1인 검수)",
    "질문마다 행 5개: 근거(질문을 만든 조각) · 같은 강의 검색 1~3 · 그 밖.",
    "  · 질문에 답하는 내용이 든 조각의 '정답' 칸에 O. 답이 여러 조각에 나뉘어 있으면 모두 O"
    "(설계 3.3.3 gold_evidence_ids).",
    "  · O는 미리 채워 두었습니다: 합성 때 답변 가능으로 만든 질문은 '근거', "
    "라벨 메모에 '검색 n'이 있으면 그 검색 조각.",
    "  · 틀린 O는 지우고, 빠진 조각은 O를 더합니다.",
    "  · 답이 든 조각이 위 4개에 없으면 '강의 조각' 시트에서 Ctrl+F로 찾아 '그 밖' 행의 '조각 이름'에 적습니다"
    "(예: 발화 0123, 교안 46쪽-2 — 쉼표로 여러 개).",
    "  · '확인 포인트'가 있는 질문(합성 땐 근거 부족이었는데 ai-1이 답변 가능으로 고친 것)은 "
    "특히 O가 맞는지 봅니다.",
    "  · 답이 든 조각을 끝내 못 찾으면 메모에 '못 찾음'(라벨을 다시 봐야 할 수 있음).",
]


def premark(label_row: dict, n_hits: int) -> tuple[set[str], str]:
    """미리 O를 칠 자리(근거 · 검색n)와 확인 포인트."""
    refs = {int(n) for n in re.findall(r"검색\s*(\d)", label_row.get("memo") or "") if 1 <= int(n) <= n_hits}
    marks = {f"검색{n}" for n in refs}
    hint = ""
    if label_row.get("synth_label") == "ANSWERABLE" or not refs:
        marks.add("근거")
    if label_row.get("synth_label") != "ANSWERABLE":
        hint = "합성 땐 근거 부족 → '근거'에 답이 정말 있는지" if not refs else "합성 땐 근거 부족 → 검색 조각 확인"
    return marks, hint


def display_names(docs: dict[str, tuple[str, str]]) -> dict[str, str]:
    """evidence_id → 강의 안에서 겹치지 않는 이름. 한 쪽이 여러 조각이면 '교안 46쪽-2'처럼 조각 번호를 붙인다."""
    cnt = collections.Counter(name for name, _ in docs.values())
    return {e: (f"{name}-{e.rsplit('_', 1)[-1]}" if cnt[name] > 1 else name) for e, (name, _) in docs.items()}


def name_index(docs: dict[str, tuple[str, str]]) -> dict[str, str]:
    """표시 이름(공백 없이) → evidence_id."""
    idx = {n.replace(" ", ""): e for e, n in display_names(docs).items()}
    if len(idx) != len(docs):
        raise ValueError("강의 안에 같은 조각 이름이 있음")
    return idx


def gold_rows(labels: list[dict], key: dict[int, dict], sel: dict[str, dict], corpus: dict) -> list[dict]:
    """답변 가능 질문마다 (근거, 검색 1~3, 그 밖) 행."""
    rows = []
    for lr in labels:
        if lr["label"] != "ANSWERABLE":
            continue
        n = lr["no"]
        q = sel[lr["pair_id"]]
        docs = corpus[q["lecture_id"]]
        names = display_names(docs)
        hits = key[n]["search_hits"]
        marks, hint = premark(lr, len(hits))
        src = q["evidence_id"]
        if src not in docs:
            raise ValueError(f"{n}번: 근거 조각 {src}가 강의 조각에 없음")
        slots = [("근거", src, names[src], docs[src][1])] + [
            (f"검색{i}", e, names[e], docs[e][1]) for i, e in enumerate(hits, 1)]
        for j, (slot, e, name, text) in enumerate(slots):
            rows.append({"no": n, "pair_id": lr["pair_id"], "lecture_id": q["lecture_id"], "slot": slot,
                         "evidence_id": e, "name": name, "text": text, "question": q["question_text"],
                         "mark": GOLD_MARK if slot in marks else None, "hint": hint if j == 0 else "",
                         "memo": lr.get("memo") or ""})
        rows.append({"no": n, "pair_id": lr["pair_id"], "lecture_id": q["lecture_id"], "slot": OTHER_SLOT,
                     "evidence_id": None, "name": None, "text": "", "question": "", "mark": None, "hint": "",
                     "memo": ""})
    return rows


GOLD_HDR = ["번호", "질문", "자리", "조각 이름", "조각 글", "정답", "확인 포인트", "ai-1 라벨 메모", "메모"]


def write_gold_sheet(path: Path, rows: list[dict], corpus: dict | None = None) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "정답 근거"
    _head(ws, GOLD_HDR, [6, 34, 7, 12, 80, 6, 26, 20, 20], "D2")
    for r in rows:
        _put(ws, [r["no"], r["question"], r["slot"], r["name"], r["text"], r["mark"], r["hint"], r["memo"], None])
    mark_col = GOLD_HDR.index("정답")
    dv = DataValidation(type="list", formula1=f'"{GOLD_MARK}"', allow_blank=True)
    ws.add_data_validation(dv)
    col = chr(65 + mark_col)
    dv.add(f"{col}2:{col}{len(rows) + 1}")
    shade = False
    for i, row in enumerate(ws.iter_rows(min_row=2)):
        if i and rows[i]["no"] != rows[i - 1]["no"]:
            shade = not shade
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if shade:
                c.fill = PatternFill("solid", fgColor="F2F2F2")
        if rows[i]["slot"] == OTHER_SLOT:
            row[GOLD_HDR.index("조각 이름")].fill = PatternFill("solid", fgColor="FFF2CC")
        else:
            row[mark_col].fill = PatternFill("solid", fgColor="FFF2CC")
    g = wb.create_sheet("하는 법")
    for line in GOLD_GUIDE:
        g.append([line])
    g.column_dimensions["A"].width = 120
    if corpus:  # '그 밖' 조각을 찾을 때 Ctrl+F로 보는 강의 전체 조각 목록
        c = wb.create_sheet("강의 조각")
        _head(c, ["강의", "조각 이름", "조각 글"], [6, 14, 110], "C2")
        for lec in sorted({r["lecture_id"] for r in rows}):
            names = display_names(corpus[lec])
            for e, (_, text) in corpus[lec].items():
                _put(c, [lec.split("_")[-1], names[e], text])
        for row in c.iter_rows(min_row=2):
            row[2].alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)


def read_gold(sheet_rows: list[tuple], key_rows: list[dict], corpus: dict) -> tuple[list[dict], dict]:
    """표 행(값) + 키 → 질문마다 gold_evidence_ids. 행 순서 · 번호 · 자리는 키와 같아야 한다."""
    if len(sheet_rows) != len(key_rows):
        raise ValueError(f"표 행 {len(sheet_rows)} ≠ 키 {len(key_rows)}(행을 지우거나 더하지 말 것)")
    hdr = {h: i for i, h in enumerate(GOLD_HDR)}
    gold: dict[int, list[str]] = {}
    memos: dict[int, str] = {}
    for v, k in zip(sheet_rows, key_rows, strict=True):
        if v[hdr["번호"]] != k["no"] or v[hdr["자리"]] != k["slot"]:
            raise ValueError(f"{k['no']}번 {k['slot']}: 표와 키 순서가 다름")
        ids = gold.setdefault(k["no"], [])
        if (v[hdr["메모"]] or "").strip():
            memos[k["no"]] = v[hdr["메모"]].strip()
        if k["slot"] == OTHER_SLOT:
            idx = name_index(corpus[k["lecture_id"]])
            for nm in re.split(r"[,，、/]", v[hdr["조각 이름"]] or ""):
                nm = nm.strip().replace(" ", "")
                if not nm:
                    continue
                if nm not in idx:
                    raise ValueError(f"{k['no']}번: 강의에 없는 조각 이름 {nm!r}")
                if idx[nm] not in ids:
                    ids.append(idx[nm])
        elif (v[hdr["정답"]] or "").strip().upper() == GOLD_MARK and k["evidence_id"] not in ids:
            ids.append(k["evidence_id"])
    pairs = {k["no"]: k["pair_id"] for k in key_rows}
    out = [{"no": n, "pair_id": pairs[n], "gold_evidence_ids": ids, "gold_memo": memos.get(n, "")}
           for n, ids in gold.items()]
    meta = {"questions": len(out), "no_gold": [r["no"] for r in out if not r["gold_evidence_ids"]],
            "multi_gold": sum(len(r["gold_evidence_ids"]) > 1 for r in out),
            "with_memo": sorted(memos)}
    return out, meta


def cmd_gold_sheet(a) -> None:
    labels = read_jsonl(a.labels)
    key = {k["no"]: k for k in read_jsonl(a.select / "label_sheet_key.jsonl")}
    sel = {r["pair_id"]: r for r in read_jsonl(a.select / "selected.jsonl")}
    corpus, _ = load_corpus(a.synth)
    rows = gold_rows(labels, key, sel, corpus)
    write_gold_sheet(a.out, rows, corpus)
    write_jsonl(a.key, [{k: r[k] for k in ("no", "pair_id", "lecture_id", "slot", "evidence_id")} for r in rows])
    qs = {r["no"] for r in rows}
    marked = collections.Counter(r["slot"] for r in rows if r["mark"])
    print(json.dumps({"questions": len(qs), "rows": len(rows), "premarked": dict(marked),
                      "hint": sum(bool(r["hint"]) for r in rows)}, ensure_ascii=False))


def cmd_gold_read(a) -> None:
    key_rows = read_jsonl(a.key)
    ws = load_workbook(a.sheet, read_only=True).worksheets[0]
    vals = [r for r in ws.iter_rows(min_row=2, values_only=True) if r[0] is not None]
    corpus, _ = load_corpus(a.synth)
    out, meta = read_gold(vals, key_rows, corpus)
    write_jsonl(a.out, out)
    print(json.dumps(meta, ensure_ascii=False))


SELF_LECTURE = "SELF_META_F26_L01"
SELF_DIR = Path("data/raw/selfrec-meta")


def selfrec_corpus(src: Path = SELF_DIR, lecture: str = SELF_LECTURE) -> dict[str, tuple[str, str]]:
    """자체 녹음 강의 색인 = 서비스가 만드는 것과 같은 조각.
    발화: STT 30초 조각(백엔드 TranscriptWindow 결과, stt/chunks.jsonl 순서 → T0001…).
    교안: 원본 PDF를 worker와 같은 방식(PyMuPDF 글 블록 → retrieval.chunk_slides, bge 토크나이저)으로
    나눈 조각 → D{쪽}_{순번}."""
    import pymupdf

    from retrieval.chunking import bge_token_spans, chunk_slides

    docs: dict[str, tuple[str, str]] = {}
    for i, c in enumerate(read_jsonl(src / "stt" / "chunks.jsonl"), 1):
        docs[f"{lecture}_T{i:04d}"] = (f"발화 T{i:02d}", c["text"])
    with pymupdf.open(src / "selfrec_meta_L01_slides_original.pdf") as doc:
        pages = [[b[4] for b in p.get_text("blocks", sort=True) if b[6] == 0] for p in doc]
    for c in chunk_slides(pages, bge_token_spans()):
        docs[f"{lecture}_D{c.page_no}_{c.part}"] = (f"교안 {c.page_no}쪽", c.text)
    return docs


def search_items(labels: Path, select: Path, opinions: Path, selfrec: Path) -> list[dict]:
    """시험 문항(제외 라벨 빼고) → [{qid, question_text, lecture_id}]."""
    sel = {r["pair_id"]: r for r in read_jsonl(select / "selected.jsonl")}
    items = []
    for r in read_jsonl(labels):
        if r["label"] == "EXCLUDE":
            continue
        s = sel[r["pair_id"]]
        items.append({"qid": r["pair_id"], "question_text": s["question_text"], "lecture_id": s["lecture_id"]})
    for r in read_jsonl(opinions):
        items.append({"qid": r["opinion_id"], "question_text": r["question_text"], "lecture_id": r["lecture_id"]})
    for r in read_jsonl(selfrec):
        items.append({"qid": r["q_id"], "question_text": r["question_text"], "lecture_id": r["lecture_id"]})
    return items


def cmd_search(a) -> None:
    """질문마다 같은 강의 안에서 후보 20개(rc-v1 하이브리드 + RRF).
    서비스(백엔드 qa.py)는 BM25 IDF를 강연 하나 안에서 구하므로, 강의마다 검색기를 따로 만든다."""
    from retrieval.config import DEFAULT_CONFIG
    from retrieval.embedding import CachedEmbedder, FakeEmbedder, GeminiEmbedder
    from retrieval.search import HybridSearcher, SearchDoc

    corpus, garbled = load_corpus(a.synth)
    corpus = {k: dict(v) for k, v in corpus.items()}
    corpus[SELF_LECTURE] = selfrec_corpus()
    items = search_items(a.labels, a.select, a.opinions, a.selfrec)
    if a.embedder == "gemini":
        cfg = DEFAULT_CONFIG
        embedder = CachedEmbedder(GeminiEmbedder(model=cfg.embedding_model, dim=cfg.embedding_dim),
                                  Path("data/interim/search/emb_cache.jsonl"))
    else:
        embedder = FakeEmbedder()
    by_lec: dict[str, list[dict]] = collections.defaultdict(list)
    for it in items:
        by_lec[it["lecture_id"]].append(it)
    missing = sorted(set(by_lec) - set(corpus))
    if missing:
        sys.exit(f"색인 없는 강의: {missing}")
    out_rows, sizes = [], {}
    for lec in sorted(by_lec):
        docs = [SearchDoc(doc_id=e, text=t, lecture_id=lec,
                          evidence_type="TRANSCRIPT" if re.search(r"_T\d+$", e) else "DOCUMENT")
                for e, (_, t) in sorted(corpus[lec].items())]
        sizes[lec] = {"docs": len(docs), "questions": len(by_lec[lec])}
        searcher = HybridSearcher(docs, embedder)
        lists = searcher.search_many([(it["question_text"], lec) for it in by_lec[lec]])
        for it, cands in zip(by_lec[lec], lists, strict=True):
            out_rows.append({**it, "candidates": cands})
        print(lec, sizes[lec], flush=True)
    a.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(a.out / "candidates.jsonl", out_rows)
    short = sum(1 for r in out_rows if len(r["candidates"]) < 20)
    meta = {"embedder": a.embedder, "config": "rc-v1 (retrieval DEFAULT_CONFIG)", "per_lecture_index": True,
            "questions": len(out_rows), "lectures": sizes, "fewer_than_20": short,
            "garbled_slides_dropped": garbled,
            "selfrec_index": "stt/chunks.jsonl + 원본 PDF chunk_slides(서비스 방식)"}
    (a.out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    keys = ("questions", "fewer_than_20", "garbled_slides_dropped")
    print(json.dumps({k: meta[k] for k in keys}, ensure_ascii=False))


LABELS3 = ("ANSWERABLE", "INSUFFICIENT_EVIDENCE", "OPINION")
SELF_QUESTION_TYPES = {"SELF-Q01": "개념", "SELF-Q02": "비교", "SELF-Q03": "개념", "SELF-Q04": "의견"}


def candidate_objects(ids: list[str], docs: dict[str, tuple[str, str]],
                      times: dict[str, tuple[int, int]]) -> list[dict]:
    """후보 ID → 3.3.3 후보 객체. 교안 쪽 번호는 ID(D{쪽}_{순번})에서, 발화 시각은 자체 녹음만(MIT OCW는 null)."""
    out = []
    for k, e in enumerate(ids, 1):
        m = re.search(r"_D(\d+)_\d+$", e)
        st, en = times.get(e, (None, None))
        out.append({"evidence_id": e, "evidence_type": "DOCUMENT" if m else "TRANSCRIPT", "evidence_text": docs[e][1],
                    "page_no": int(m.group(1)) if m else None, "start_ms": st, "end_ms": en, "rank": k})
    return out


def cmd_assemble(a) -> None:
    """후보 검색 결과 + 라벨 → test.jsonl(3.3.3 EVAL_FIELDS), 평가용 교안 조각(es) = 기존 es + 자체 녹음 원본 PDF.
    정답 근거는 --gold(qid → [evidence_id])가 있으면 넣고, 없으면 빈 목록(초안)."""
    import pymupdf
    from synth_batch import english_term_ratio

    from retrieval.chunking import bge_token_spans, chunk_slides

    corpus, _ = load_corpus(a.synth)
    corpus = {k: dict(v) for k, v in corpus.items()}
    corpus[SELF_LECTURE] = selfrec_corpus()
    times = {f"{SELF_LECTURE}_T{i:04d}": (c["start_ms"], c["end_ms"])
             for i, c in enumerate(read_jsonl(SELF_DIR / "stt" / "chunks.jsonl"), 1)}
    cands = {r["qid"]: r for r in read_jsonl(a.candidates / "candidates.jsonl")}
    sel = {r["pair_id"]: r for r in read_jsonl(a.select / "selected.jsonl")}
    gold: dict[str, list[str]] = {}
    for path in a.gold or []:  # gold-read 결과(pair_id) 여러 개 또는 qid 키 jsonl
        for r in read_jsonl(path):
            qid = r.get("qid") or r["pair_id"]
            if qid in gold:
                raise ValueError(f"정답 근거 중복: {qid}")
            gold[qid] = r["gold_evidence_ids"]
    dropped: dict[str, list[str]] = {}  # 사람이 고른 정답 근거 중 후보 20개 밖이라 뺀 것
    rows = []

    def row(qid, lec, course, q, label, rv1, rv2, source, qsrc, qtype, gold_ids):
        c = cands[qid]
        assert c["lecture_id"] == lec and c["question_text"] == q, qid
        cand = candidate_objects(c["candidates"], corpus[lec], times)
        ids = {x["evidence_id"] for x in cand}
        g = [e for e in gold_ids if e in ids] if label == "ANSWERABLE" else []
        if label == "ANSWERABLE" and len(g) < len(gold_ids):
            dropped[qid] = [e for e in gold_ids if e not in ids]
        return {"eval_question_id": qid, "course_id": course, "lecture_id": lec, "question_text": q,
                "candidates": cand, "label": label, "target": 1 if label == "ANSWERABLE" else 0,
                "gold_evidence_ids": g, "gold_in_candidates": bool(g), "label_source": "HUMAN",
                "label_reviewer1": rv1, "label_reviewer2": rv2, "source": source, "question_source": qsrc,
                "split": "TEST", "dataset_version": a.dataset_version, "question_lang": "ko",
                "question_type": qtype, "has_english_term": english_term_ratio(q) > 0}

    for r in read_jsonl(a.labels):
        if r["label"] == "EXCLUDE":
            continue
        s = sel[r["pair_id"]]
        rv2 = r["label_reviewer2"] if r["label_reviewer2"] in LABELS3 else None
        rows.append(row(r["pair_id"], s["lecture_id"], s["course_id"], s["question_text"], r["label"],
                        r["label_reviewer1"], rv2, "MIT_OCW", "SYNTHETIC", s["question_type"],
                        gold.get(r["pair_id"], [])))
    for o in read_jsonl(a.opinions):
        rows.append(row(o["opinion_id"], o["lecture_id"], o["course_id"], o["question_text"], "OPINION",
                        "OPINION", None, "MIT_OCW", "HUMAN", "의견", []))
    for q in read_jsonl(a.selfrec):
        ref = q["gold_evidence_ref"]
        g = []
        if ref and ref.startswith("T"):
            g = [f"{SELF_LECTURE}_T{int(ref[1:]):04d}"]
        elif ref and ref.startswith("p"):
            g = [e for e in corpus[SELF_LECTURE] if re.search(rf"_D{int(ref[1:])}_\d+$", e)]
        rows.append(row(q["q_id"], q["lecture_id"], q["course_id"], q["question_text"], q["label"], q["label"], None,
                        "SELF_RECORDING", "HUMAN", SELF_QUESTION_TYPES[q["q_id"]], g))
    a.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(a.out / "test.jsonl", rows)

    # 평가용 교안 조각: 기존 es + 자체 녹음 원본 PDF(서비스 방식 조각)
    es = read_jsonl(a.es / "eval_reference_chunks.jsonl")
    with pymupdf.open(SELF_DIR / "selfrec_meta_L01_slides_original.pdf") as doc:
        pages = [[b[4] for b in p.get_text("blocks", sort=True) if b[6] == 0] for p in doc]
    own = [{"lecture_id": SELF_LECTURE, "source_key": f"{SELF_LECTURE}_D{c.page_no}_{c.part}", "page_no": c.page_no,
            "chunk_index": c.part, "text": c.text} for c in chunk_slides(pages, bge_token_spans())]
    write_jsonl(a.out / "eval_reference_chunks.jsonl", es + own)
    meta = json.loads((a.es / "meta.json").read_text(encoding="utf-8"))
    meta.update({"name": a.out.name, "created": "2026-12-05", "base": a.es.name,
                 "added": {"SELF_META_F26_L01": len(own)},
                 "added_note": "자체 녹음 원본 PDF(37쪽)를 worker 방식(PyMuPDF 글 블록 → chunk_slides)으로 나눔. "
                               "6.172 한국어 교안 조각은 넣지 않음"
                               "(B안이면 서비스에 안 올림, 평가용_교안조각_추가.md)."})
    meta.setdefault("counts", {})["SELF_META_F26"] = len(own)
    (a.out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    cnt = collections.Counter(r["label"] for r in rows)
    ans = [r for r in rows if r["label"] == "ANSWERABLE"]
    summary = {"rows": len(rows), "labels": dict(cnt), "escalate": cnt["INSUFFICIENT_EVIDENCE"] + cnt["OPINION"],
               "answerable_with_gold": sum(1 for r in ans if r["gold_evidence_ids"]), "answerable": len(ans),
               "answerable_no_gold": [r["eval_question_id"] for r in ans if not r["gold_evidence_ids"]
                                      and r["eval_question_id"] in gold],
               "answerable_gold_missing": sum(1 for r in ans if r["eval_question_id"] not in gold
                                              and r["source"] != "SELF_RECORDING"),
               "gold_outside_candidates": dropped,
               "two_reviewers": sum(1 for r in rows if r["label_reviewer2"]),
               "source": dict(collections.Counter(r["source"] for r in rows)),
               "question_source": dict(collections.Counter(r["question_source"] for r in rows)),
               "eval_chunks": len(es) + len(own), "dataset_version": a.dataset_version}
    (a.out / "assemble_meta.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sheets")
    s.add_argument("--synth", type=Path, default=SYN)
    s.add_argument("--select", type=Path, default=TEST_DIR / "select-v4")
    s.add_argument("--out-dir", type=Path, required=True, help="엑셀을 둘 곳(예: 바탕화면)")
    s.add_argument("--seed", type=int, default=20261202)
    s.set_defaults(fn=cmd_sheets)
    s = sub.add_parser("labels")
    s.add_argument("--select", type=Path, default=TEST_DIR / "select-v4")
    s.add_argument("--main", type=Path, required=True)
    s.add_argument("--blind", type=Path)
    s.add_argument("--opinions", type=Path, help="opinion_questions.jsonl(기준 숫자에 더함)")
    s.add_argument("--out", type=Path, default=TEST_DIR / "labels-v1")
    s.set_defaults(fn=cmd_labels)
    s = sub.add_parser("opinion")
    s.add_argument("--rows", type=Path, default=TEST_DIR / "opinion-sheet-v1" / "rows.jsonl")
    s.add_argument("--sheet", type=Path, required=True)
    s.add_argument("--out", type=Path, default=TEST_DIR / "opinion-v1")
    s.add_argument("--default-author", default="", help="작성자 칸이 비었을 때 넣을 이름")
    s.set_defaults(fn=cmd_opinion)
    s = sub.add_parser("ai-export")
    s.add_argument("--synth", type=Path, default=SYN)
    s.add_argument("--select", type=Path, default=TEST_DIR / "select-v4")
    s.add_argument("--out", type=Path, default=TEST_DIR / "ai-check-v1")
    s.add_argument("--size", type=int, default=50)
    s.set_defaults(fn=cmd_ai_export)
    s = sub.add_parser("ai-import")
    s.add_argument("--labels", type=Path, default=TEST_DIR / "labels-v1" / "labels.jsonl")
    s.add_argument("--synth", type=Path, default=SYN)
    s.add_argument("--select", type=Path, default=TEST_DIR / "select-v4")
    s.add_argument("--answers", type=Path, default=TEST_DIR / "ai-check-v1", help="answer_NN.txt를 둔 폴더")
    s.add_argument("--out", type=Path, required=True, help="다시 볼 문항 엑셀")
    s.set_defaults(fn=cmd_ai_import)
    s = sub.add_parser("apply", help="다시 본 표의 최종 라벨을 labels.jsonl에 반영")
    s.add_argument("--labels", type=Path, required=True)
    s.add_argument("--sheet", type=Path, required=True)
    s.add_argument("--final-header", default="최종")
    s.add_argument("--note", required=True)
    s.add_argument("--out", type=Path, required=True)
    s.set_defaults(fn=cmd_apply)
    s = sub.add_parser("nogold", help="정답 근거를 못 고른 답변 가능 문항 → 근거 부족(새 labels 폴더)")
    s.add_argument("--labels", type=Path, required=True)
    s.add_argument("--gold", type=Path, nargs="+", required=True, help="gold-read 결과 jsonl(여러 개)")
    s.add_argument("--opinions", type=Path, default=TEST_DIR / "opinion-v1" / "opinion_questions.jsonl")
    s.add_argument("--note", default="정답 근거 확인에서 근거 없음 → 근거 부족(ai-1 12-05)")
    s.add_argument("--out", type=Path, required=True)
    s.set_defaults(fn=cmd_nogold)
    s = sub.add_parser("gold-sheet", help="답변 가능 질문의 정답 근거 확인표(미리 표시)")
    s.add_argument("--labels", type=Path, required=True)
    s.add_argument("--synth", type=Path, default=SYN)
    s.add_argument("--select", type=Path, default=TEST_DIR / "select-v4")
    s.add_argument("--out", type=Path, required=True, help="엑셀")
    s.add_argument("--key", type=Path, required=True, help="행 → 조각 키(jsonl)")
    s.set_defaults(fn=cmd_gold_sheet)
    s = sub.add_parser("gold-read", help="채운 정답 근거 표 → gold.jsonl")
    s.add_argument("--sheet", type=Path, required=True)
    s.add_argument("--key", type=Path, required=True)
    s.add_argument("--synth", type=Path, default=SYN)
    s.add_argument("--out", type=Path, required=True)
    s.set_defaults(fn=cmd_gold_read)
    s = sub.add_parser("search", help="시험 문항마다 같은 강의 후보 20개(강의별 색인)")
    s.add_argument("--labels", type=Path, default=TEST_DIR / "labels-v4" / "labels.jsonl")
    s.add_argument("--select", type=Path, default=TEST_DIR / "select-v4")
    s.add_argument("--opinions", type=Path, default=TEST_DIR / "opinion-v1" / "opinion_questions.jsonl")
    s.add_argument("--selfrec", type=Path, default=Path("data/interim/test-selfrec/questions-v1/questions.jsonl"))
    s.add_argument("--synth", type=Path, default=SYN)
    s.add_argument("--embedder", choices=("fake", "gemini"), default="fake")
    s.add_argument("--out", type=Path, required=True)
    s.set_defaults(fn=cmd_search)
    s = sub.add_parser("assemble", help="후보 + 라벨 → test.jsonl, 평가용 교안 조각(+ 자체 녹음)")
    s.add_argument("--candidates", type=Path, default=TEST_DIR / "cand-v1")
    s.add_argument("--labels", type=Path, default=TEST_DIR / "labels-v4" / "labels.jsonl")
    s.add_argument("--select", type=Path, default=TEST_DIR / "select-v4")
    s.add_argument("--opinions", type=Path, default=TEST_DIR / "opinion-v1" / "opinion_questions.jsonl")
    s.add_argument("--selfrec", type=Path, default=Path("data/interim/test-selfrec/questions-v1/questions.jsonl"))
    s.add_argument("--synth", type=Path, default=SYN)
    s.add_argument("--es", type=Path, default=Path("data/processed/es-draft-3"))
    s.add_argument("--gold", type=Path, nargs="*",
                   help="gold-read 결과(pair_id) 또는 qid → gold_evidence_ids jsonl, 여러 개. "
                        "없으면 6.172 정답 근거 빈 초안")
    s.add_argument("--dataset-version", required=True)
    s.add_argument("--out", type=Path, required=True)
    s.set_defaults(fn=cmd_assemble)
    a = ap.parse_args()
    if getattr(a, "out", None) and a.cmd in ("labels", "opinion"):
        a.out.mkdir(parents=True, exist_ok=True)
    a.fn(a)


if __name__ == "__main__":
    main()
