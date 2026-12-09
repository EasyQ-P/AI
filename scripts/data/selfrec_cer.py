"""자체 녹음 강의 STT 문자 오류율(CER) 계산 (설계서 9.1 4) STT 정확도, 목표 ≤ 10%).

정답 전사본 = 녹음용 대본 + 차이 목록 판정 반영(자체녹음_기준.md: 대본을 바탕으로 실제 말한 대로 고친 것).
- 대본(`script_read_actual.txt`)에서 `[교안 n]` · 괄호(안 읽음) · `【보충】` 표시를 뺀다.
- 차이 목록(`녹음_대본_STT_차이목록.xlsx`, 대본과 STT를 글자 단위로 맞춰 다른 곳만 모은 182행)의 판정:
  각 행은 앞뒤 문맥 + 【다른 부분】이고, 판정에 따라 대본의 【】 자리만 바꾼다.
  - "내가 다르게 말함" → G칸(실제로 말한 것)으로. G칸은 【】 자리 글만 적거나 D칸 전체를 고쳐 적어도 됨,
    말 안 한 부분이면 '-'.
  - "띄어쓰기·표기만" → 같은 말의 표기 차이(숫자 · 영어 표기 등). E칸(STT)의 【】 글로 바꿔
    오류로 세지 않는다. 설계서의 "영어 용어는 양쪽을 교안 용어 목록 표기로 맞춘다"와 같은 효과.
  - "STT 틀림" → 대본 그대로(오류로 셈).
  - "둘 다" → 내가 다르게 말했고 STT도 틀림. 정답은 G칸(내가 다르게 말함과 같이 처리, 개수만 따로).
  구간 안 행이 하나라도 판정이 비어 있으면 계산하지 않는다.
- 구간: `[교안 FROM]`부터 `[교안 TO]` 앞까지(동의 문구는 [교안 1] 앞이라 빠짐). 20분에 맞는 TO는
  `--pages`로 쪽마다 STT 시각을 보고 고른다(16분 이후 STT 시각은 몰아 보내기 때문에 대략값).

인식 결과 = STT 확정 문장(`stt/finals.jsonl`)을 이어 붙인 글. 양쪽 모두 띄어쓰기 · 문장부호를 지우고(9.1 4)
절차 3) 글자 편집 거리를 잰다. 정답 구간은 전부 맞추고 인식 결과는 구간에 해당하는 부분만 쓰도록 인식 결과의
앞뒤 남는 글은 세지 않는다(구간 경계를 시각으로 자르지 않아도 됨).
CER = 편집 거리(대체 + 삭제 + 삽입) ÷ 정답 글자 수. STT 끊김(09:58)으로 빠진 글은 삭제로 들어간다.

출력: `--out` 폴더에 result.json(CER · 글자 수 · 판정 개수 · 입력 sha256)과 diff.txt(다른 곳 목록, 사람 확인용).
  python scripts/data/selfrec_cer.py --pages                    # 쪽별 STT 시각만 보기
  python scripts/data/selfrec_cer.py --to-page 21 --out data/interim/selfrec-cer/v1
서비스 본 측정(12-06 결정): 녹음을 서비스에 재생한 뒤 백-1이 내보낸 TRANSCRIPT 조각으로.
  python scripts/data/selfrec_cer.py --chunks 자체녹음_조각.jsonl --to-page 21 \\
      --out data/interim/selfrec-cer/service-v1
  차이 목록 판정은 대본 쪽(【】 자리)에 반영되므로 그대로 다시 쓴다. diff.txt에서 새로 생긴 차이만 판정하면 된다.
"""
import argparse
import difflib
import hashlib
import json
import re
import sys
from pathlib import Path

import numpy as np

SELF = Path("data/raw/selfrec-meta")
DIFF_XLSX = Path.home() / "Desktop/녹음강의_메타데이터/녹음_대본_STT_차이목록.xlsx"
TARGET = 0.10
SAID = "내가다르게말함"
SPELL = "띄어쓰기표기만"
STT_WRONG = "STT틀림"
BOTH = "둘다"  # 내가 다르게 말했고 STT도 틀림 → 정답은 G칸(STT 오류는 G칸 기준으로 셈)
_MARK = re.compile(r"\[교안 ?(\d+)\]")
_PUNCT = re.compile(r"[\s\W_]")


def norm(text: str) -> str:
    """띄어쓰기 · 문장부호 제거(9.1 4) 절차 3). 글자 · 숫자만 남김."""
    return _PUNCT.sub("", text or "")


def norm_with_pages(script: str) -> tuple[str, dict[int, int]]:
    """대본 → (정규화 글, {교안 쪽: 그 쪽이 시작하는 정규화 글 위치})."""
    out, pages, pos = [], {}, 0
    for m in _MARK.finditer(script + "[교안 0]"):
        piece = script[pos:m.start()]
        piece = re.sub(r"\([^)]*\)", "", piece)
        piece = piece.replace("【보충】", "")
        out.append(norm(piece))
        if m.start() < len(script):
            pages[int(m.group(1))] = sum(map(len, out))
        pos = m.end()
    return "".join(out), pages


def judge_key(value) -> str:
    return re.sub(r"[\s·・ㆍ.]", "", str(value or ""))


def split_mark(cell: str) -> tuple[str, str, str]:
    """'앞【다른 부분】뒤' → 정규화한 (앞, 다른 부분, 뒤). 【】가 없으면 전체를 다른 부분으로."""
    m = re.match(r"(.*?)【(.*?)】(.*)$", cell, re.S)
    if not m:
        return "", norm(cell), ""
    return norm(m.group(1)), norm(m.group(2)), norm(m.group(3))


def said_part(said: str, pre: str, suf: str) -> str:
    """G칸 → 【】 자리에 들어갈 글. 【】로 표시했으면 그 안, D칸 앞뒤 글까지 적었으면 떼어 냄, 아니면 전체.
    말 안 한 부분은 '-'(정규화하면 빈 글)."""
    if "【" in said:
        return split_mark(said)[1]
    g = norm(said)
    if (pre or suf) and len(g) >= len(pre) + len(suf) and g.startswith(pre) and g.endswith(suf):
        return g[len(pre):len(g) - len(suf)]
    return g


def apply_judgments(ref: str, pages: dict[int, int], rows: list[dict], lo: int, hi: int):
    """차이 목록 판정을 정답 글에 반영. rows: {no, ref, stt, judge, said}(D · E칸은 【】 포함 그대로).

    D칸(앞 문맥 + 【다른 부분】 + 뒤 문맥)을 대본에서 순서대로 찾아 【】 자리만 바꾼다(이웃 행끼리 문맥이 겹침).
    구간 [lo, hi) 안 행만 반영하고, 판정이 빈 행이 있으면 ValueError. (새 글, 새 쪽 위치, 판정 개수, 새 lo, 새 hi)."""
    found, pos, last = [], 0, -1
    for r in rows:
        pre, mid, suf = split_mark(r["ref"])
        d = pre + mid + suf
        p = ref.find(d, pos) if d else -1
        while p >= 0 and p + len(pre) <= last:  # 앞 행의 다른 부분보다 뒤여야 함
            p = ref.find(d, p + 1)
        if p < 0:
            raise ValueError(f"차이 목록 {r['no']}번 대본 글을 대본에서 못 찾음")
        s = p + len(pre)
        found.append((s, len(mid), r, pre, suf))
        pos, last = p, s
    inside = [f for f in found if lo <= f[0] and f[0] + f[1] <= hi]
    empty = [f[2]["no"] for f in inside if judge_key(f[2]["judge"]) not in (SAID, SPELL, STT_WRONG, BOTH)]
    if empty:
        raise ValueError(f"구간 안 판정이 비었거나 알 수 없는 값인 행 {len(empty)}개: {empty[:20]}")
    counts = {SAID: 0, BOTH: 0, SPELL: 0, STT_WRONG: 0}
    for s, n, r, pre, suf in reversed(inside):  # 뒤에서부터 바꿔야 앞 위치가 안 밀림
        k = judge_key(r["judge"])
        counts[k] += 1
        if k in (SAID, BOTH):
            if r["said"] is None:
                raise ValueError(f"{r['no']}번: {r['judge']}인데 G칸이 비었음(말 안 했으면 -)")
            new = said_part(r["said"], pre, suf)
        elif k == SPELL:
            new = split_mark(r["stt"])[1]
        else:
            continue
        delta = len(new) - n
        ref = ref[:s] + new + ref[s + n:]
        pages = {pg: (q + delta if q > s else q) for pg, q in pages.items()}
        hi += delta
    return ref, pages, counts, lo, hi


def edit_distance_free_ends(ref: str, hyp: str) -> int:
    """ref 전체를 hyp의 어느 연속 부분과 맞췄을 때 최소 편집 거리(hyp 앞뒤 남는 글은 공짜)."""
    if not ref:
        return 0
    h = np.frombuffer(hyp.encode("utf-32-le"), dtype=np.uint32)
    idx = np.arange(len(h) + 1)
    prev = np.zeros(len(h) + 1, dtype=np.int64)  # 첫 줄 0 = hyp 어디서 시작해도 됨
    for i, ch in enumerate(ref, 1):
        cand = np.empty_like(prev)
        cand[0] = i
        cand[1:] = np.minimum(prev[:-1] + (h != ord(ch)), prev[1:] + 1)
        prev = np.minimum.accumulate(cand - idx) + idx  # 같은 줄 왼쪽에서 오는 삽입
    return int(prev.min())  # hyp 어디서 끝나도 됨


def hyp_with_times(finals: list[dict]) -> tuple[str, list[tuple[int, int, int]]]:
    """확정 문장 → (정규화 글, [(글 시작 위치, start_ms, end_ms)])."""
    text, spans = [], []
    n = 0
    for f in finals:
        t = norm(f["text"])
        spans.append((n, f["start_ms"], f["end_ms"]))
        text.append(t)
        n += len(t)
    return "".join(text), spans


def service_chunks(rows: list[dict], session_id: str | None = None) -> list[dict]:
    """서비스 TRANSCRIPT 조각 내보내기(knowledge_chunks: content · start_ms · end_ms) → 확정 문장 형식.
    서비스는 STT 확정 문장을 약 30초씩 차례로 이어 붙여 조각 하나로 저장한다(백엔드 live/audio.py
    TranscriptWindow, 문장은 한 조각에만 들어가 겹치지 않음). 그래서 조각을 시각 순서로 이어 붙이면 인식 결과다."""
    if any("source_type" in r for r in rows):
        rows = [r for r in rows if r.get("source_type") == "TRANSCRIPT"]
    if session_id:
        rows = [r for r in rows if r.get("session_id") == session_id]
    sessions = {r.get("session_id") for r in rows}
    if len(sessions) > 1:
        raise SystemExit(f"강연(session_id)이 {len(sessions)}개 섞여 있음 → --session-id로 하나만")
    rows = sorted(rows, key=lambda r: r["start_ms"])
    return [{"text": r.get("content", r.get("text")), "start_ms": r["start_ms"], "end_ms": r["end_ms"]} for r in rows]


def ms_at(spans, offset: int) -> int:
    ms = spans[0][1]
    for start, s_ms, _ in spans:
        if start <= offset:
            ms = s_ms
    return ms


def page_times(ref: str, pages: dict[int, int], hyp: str, spans) -> dict[int, int]:
    """쪽 시작 위치를 인식 결과에 대략 맞춰 STT 시각(ms)으로(구간 고르기용, 정확하지 않음)."""
    sm = difflib.SequenceMatcher(None, ref, hyp, autojunk=False)
    blocks = sm.get_matching_blocks()
    out = {}
    for pg, q in sorted(pages.items()):
        best = None
        for a, b, size in blocks:  # 쪽 시작 위치 이전에서 시작한 맞은 덩어리 중 마지막
            if size and a <= q:
                best = b + min(q - a, size)
        if best is not None:
            out[pg] = ms_at(spans, best)
    return out


def read_rows(xlsx: Path) -> list[dict]:
    import openpyxl
    ws = openpyxl.load_workbook(xlsx, read_only=True).worksheets[0]
    rows = []
    for v in ws.iter_rows(min_row=2, values_only=True):
        if v[0] is None:
            continue
        rows.append({"no": v[0], "time": v[1], "ref": str(v[3] or ""), "stt": str(v[4] or ""),
                     "judge": v[5], "said": None if v[6] is None else str(v[6])})
    return rows


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def mmss(ms: int) -> str:
    return f"{ms // 60000:02d}:{ms // 1000 % 60:02d}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--script", type=Path, default=SELF / "script_read_actual.txt")
    ap.add_argument("--finals", type=Path, default=SELF / "stt/finals.jsonl")
    ap.add_argument("--chunks", type=Path,
                    help="서비스 TRANSCRIPT 조각 내보내기(JSONL: content · start_ms · end_ms). 주면 --finals 대신 씀")
    ap.add_argument("--session-id", help="--chunks에 강연이 여러 개 섞였을 때 고를 session_id")
    ap.add_argument("--diff", type=Path, default=DIFF_XLSX)
    ap.add_argument("--from-page", type=int, default=1)
    ap.add_argument("--to-page", type=int, help="이 쪽 앞까지(이 쪽은 안 넣음)")
    ap.add_argument("--pages", action="store_true", help="쪽별 대략 STT 시각만 보이고 끝")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--said", action="append", default=[], metavar="번호=글",
                    help="G칸 대신 쓸 값(엑셀을 안 고치고 채팅으로 받은 판정, 예: 50=-). result.json에 남김")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    ref, pages = norm_with_pages(a.script.read_text(encoding="utf-8"))
    hyp_path = a.chunks or a.finals
    finals = [json.loads(line) for line in hyp_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if a.chunks:
        finals = service_chunks(finals, a.session_id)
    hyp, spans = hyp_with_times(finals)
    if a.pages:
        times = page_times(ref, pages, hyp, spans)
        for pg in sorted(pages):
            print(f"교안 {pg:>2}  정답 글 위치 {pages[pg]:>6}  STT 약 {mmss(times[pg]) if pg in times else '-'}")
        print("※ 16분 이후 STT가 글을 몰아 보내 시각이 앞당겨져 있음(대략값).")
        return 0
    if a.to_page is None or a.out is None:
        ap.error("--to-page와 --out이 필요함(먼저 --pages로 쪽별 시각 확인)")
    if a.from_page not in pages or a.to_page not in pages or a.to_page <= a.from_page:
        ap.error("교안 쪽 번호가 대본에 없거나 순서가 틀림")
    lo, hi = pages[a.from_page], pages[a.to_page]
    rows = read_rows(a.diff)
    said = dict(x.split("=", 1) for x in a.said)
    for r in rows:
        if str(r["no"]) in said:
            r["said"] = said[str(r["no"])]
    ref, pages, counts, lo, hi = apply_judgments(ref, pages, rows, lo, hi)
    seg = ref[lo:hi]
    dist = edit_distance_free_ends(seg, hyp)
    cer = dist / len(seg)
    times = page_times(ref, pages, hyp, spans)
    result = {
        "cer": round(cer, 4), "target": TARGET, "pass": cer <= TARGET,
        "edit_distance": dist, "ref_chars": len(seg),
        "segment": {"from_page": a.from_page, "to_page_exclusive": a.to_page,
                    "stt_approx": [mmss(times.get(a.from_page, 0)), mmss(times.get(a.to_page, 0))]},
        "judgments_in_segment": {"내가 다르게 말함": counts[SAID], "둘 다": counts[BOTH],
                                 "띄어쓰기·표기만": counts[SPELL], "STT 틀림": counts[STT_WRONG]},
        "normalize": "띄어쓰기 · 문장부호(\\s \\W _) 제거, 대소문자 그대로",
        "said_override": said,
        "hyp_source": "service_chunks" if a.chunks else "finals",
        "inputs": {p.name: sha(p) for p in (a.script, hyp_path, a.diff)},
    }
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    sm = difflib.SequenceMatcher(None, seg, hyp, autojunk=False)
    with open(a.out / "diff.txt", "w", encoding="utf-8") as f:
        f.write("# 정답 구간 vs STT(정규화 글, difflib 대략 정렬, 사람 확인용)\n")
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op != "equal" and not (op == "insert" and i1 in (0, len(seg))):
                f.write(f"{op}\t{seg[i1:i2]}\t{hyp[j1:j2]}\n")
    print(json.dumps({k: result[k] for k in ("cer", "pass", "edit_distance", "ref_chars", "segment",
                                             "judgments_in_segment")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
