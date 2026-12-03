"""시험셋 6.172 합성 질문 고르기 (설계서 3.3.4 시험셋, 9.2).

합성 배치(test-6172-v3_1-*)의 pairs.jsonl에서 강의마다 같은 수로 답변 가능 · 근거 부족 질문을 고른다.
- 한 청크에서는 질문 하나만 쓴다(같은 근거 문단이 겹치지 않게).
- 겹침 범위(답변 가능 0.40~0.65, 근거 부족 0.20~0.55) 밖 질문은 쓰지 않는다.
  L02는 범위 맞춤(refit)을 하지 않아 여기서 거른다.
- 질문 글이 같은 쌍은 하나만 남긴다.
- 글꼴이 깨진 교안 조각(looks_garbled)은 쓰지 않는다(12-02, 6.172 교안의 약 31%).
- 의견(OPINION)은 따로 opinion_candidates.jsonl로만 뽑는다. 시험셋에는 쓰지 않는다
  (12-03: 의견 질문은 팀이 직접 씀, 설계 3.3.4 — test_build.py opinion).

사용(레포 루트에서):
    python scripts/data/test_select.py --out data/interim/test-6172/select-v4 \
        --per-lecture-a 29 --per-lecture-ie 60 --slides-a 25 --slides-ie 30 --opinion 100
"""
import argparse
import datetime as dt
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from synth_batch import overlap  # noqa: E402

BATCHES = ["test-6172-v3_1-L02", "test-6172-v3_1-L06L09", "test-6172-v3_1-L11", "test-6172-v3_1-L14"]
# 교안 근거(DOCUMENT) 질문 배치. 조각이 강의마다 고르지 않아(건너뛴 조각이 많음) 강의 구분 없이 고른다.
SLIDE_BATCH = "test-6172-slides-q-v1"
RANGE = {"ANSWERABLE": (0.40, 0.65), "INSUFFICIENT_EVIDENCE": (0.20, 0.55)}
PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[]^_`{|}~")
# 깨진 글꼴에 자주 나오고 보통 글 · 수식에는 드문 기호
ODD = set("$%!#&'\"@;:<>?^~`|")
LETTER_RE = re.compile(r"[A-Za-z가-힣]")
NON_LETTER_RUN_RE = re.compile(r"[^\sA-Za-z가-힣]+")


def looks_garbled(text: str, window: int = 40) -> bool:
    """PDF 글꼴이 깨져 나온 부분(주로 6.172 코드 쪽)이 있으면 True. 셋 중 하나라도 걸리면 깨진 것으로 본다.

    1) 공백을 뺀 40자 창에서 기호가 40% 이상이고 소문자 · 한글이 5% 이하
    2) 글자(영문 · 한글)가 하나도 없는 5자 이상 줄에 ODD 기호가 2개 이상(예: 4$,'4" -54,./6/)
    3) 글자 없이 이어진 덩어리에 ODD 기호가 3개 이상(예: 문장 속 %)")!,)
    보통 코드는 식별자(글자)가 섞여 덩어리가 끊기므로 잘 걸리지 않는다. 걸린 조각은 안 쓰는 쪽으로 보수적으로 고른다.
    """
    t = re.sub(r"\s", "", text)
    for i in range(0, max(1, len(t) - window), 10):
        s = t[i : i + window]
        if len(s) < window:
            break
        punct = sum(ch in PUNCT for ch in s) / window
        low = sum(ch.islower() or "가" <= ch <= "힣" for ch in s) / window
        if punct >= 0.4 and low <= 0.05:
            return True
    for line in text.splitlines():
        s = line.strip()
        if len(s) >= 5 and not LETTER_RE.search(s) and sum(ch in ODD for ch in s) >= 2:
            return True
    return any(sum(ch in ODD for ch in run) >= 3 for run in NON_LETTER_RUN_RE.findall(text))


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def in_range(p: dict) -> bool:
    lo, hi = RANGE[p["label"]]
    return lo <= overlap(p["question_text"], p["evidence_text"]) <= hi


def select(pairs: list[dict], per_a: int, per_ie: int, seed: int) -> tuple[list[dict], dict]:
    """강의마다 청크를 섞어 앞에서부터 답변 가능 per_a · 근거 부족 per_ie를 채운다(청크당 하나)."""
    rng = random.Random(seed)
    seen_q: set[str] = set()
    by_lec: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))
    dropped = Counter()
    for p in pairs:
        if p["label"] not in RANGE:
            continue
        if not in_range(p):
            dropped["out_of_range"] += 1
            continue
        if looks_garbled(p["evidence_text"]):
            dropped["garbled_evidence"] += 1
            continue
        if p["question_text"] in seen_q:
            dropped["duplicate_text"] += 1
            continue
        seen_q.add(p["question_text"])
        by_lec[p["lecture_id"]][p["evidence_id"]][p["label"]] = p
    picked, short = [], {}
    for lec in sorted(by_lec):
        chunks = sorted(by_lec[lec])
        rng.shuffle(chunks)
        need = {"ANSWERABLE": per_a, "INSUFFICIENT_EVIDENCE": per_ie}
        # 근거 부족을 먼저(필요 수가 더 많다), 그다음 답변 가능. 한 청크는 한 번만.
        used: set[str] = set()
        for label in ("INSUFFICIENT_EVIDENCE", "ANSWERABLE"):
            for ev in chunks:
                if need[label] == 0:
                    break
                if ev in used or label not in by_lec[lec][ev]:
                    continue
                picked.append(by_lec[lec][ev][label])
                used.add(ev)
                need[label] -= 1
        if any(need.values()):
            short[lec] = need
    return picked, {"dropped": dict(dropped), "short": short}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path("data/interim/synth"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per-lecture-a", type=int, default=26)
    ap.add_argument("--per-lecture-ie", type=int, default=54)
    ap.add_argument("--slides-a", type=int, default=0, help="교안 근거 답변 가능 수(강의 구분 없이)")
    ap.add_argument("--slides-ie", type=int, default=0, help="교안 근거 근거 부족 수(강의 구분 없이)")
    ap.add_argument("--opinion", type=int, default=100)
    # 20261202~61 중 평균 겹침 차이가 가장 작은 seed(발화만 0.080, select-v2 0.083, select-v3 0.087, select-v4 0.090)
    ap.add_argument("--seed", type=int, default=20261227)
    args = ap.parse_args()

    pairs = [p for b in BATCHES for p in read_jsonl(args.root / b / "pairs.jsonl")]
    picked, info = select(pairs, args.per_lecture_a, args.per_lecture_ie, args.seed)
    if args.slides_a or args.slides_ie:
        slides = [{**p, "lecture_id": "ALL"} for p in read_jsonl(args.root / SLIDE_BATCH / "pairs.jsonl")]
        orig = {p["pair_id"]: p["lecture_id"] for p in read_jsonl(args.root / SLIDE_BATCH / "pairs.jsonl")}
        s_picked, s_info = select(slides, args.slides_a, args.slides_ie, args.seed)
        picked += [{**p, "lecture_id": orig[p["pair_id"]]} for p in s_picked]
        info["slides"] = s_info
    picked.sort(key=lambda p: p["pair_id"])

    ops = sorted((p for p in pairs if p["label"] == "OPINION"), key=lambda p: p["pair_id"])
    random.Random(args.seed).shuffle(ops)
    ops = sorted(ops[: args.opinion], key=lambda p: p["pair_id"])

    args.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(args.out / "selected.jsonl", picked)
    write_jsonl(args.out / "opinion_candidates.jsonl", ops)
    ov = defaultdict(list)
    for p in picked:
        ov[p["label"]].append(overlap(p["question_text"], p["evidence_text"]))
    meta = {
        "created": dt.date.today().isoformat(),
        "batches": BATCHES + ([SLIDE_BATCH] if args.slides_a or args.slides_ie else []),
        "seed": args.seed,
        "per_lecture": {"ANSWERABLE": args.per_lecture_a, "INSUFFICIENT_EVIDENCE": args.per_lecture_ie},
        "slides": {"ANSWERABLE": args.slides_a, "INSUFFICIENT_EVIDENCE": args.slides_ie},
        "by_evidence_type": Counter(f'{p["evidence_type"]}|{p["label"]}' for p in picked),
        "range": RANGE,
        "selected": len(picked),
        "by_label": Counter(p["label"] for p in picked),
        "by_lecture_label": Counter(f'{p["lecture_id"]}|{p["label"]}' for p in picked),
        "mean_overlap": {k: round(sum(v) / len(v), 3) for k, v in ov.items()},
        "opinion_candidates": len(ops),
        "opinion_note": "L02 AI 합성 의견. 시험셋에는 쓰지 않음(의견은 팀 직접 작성, 설계 3.3.4)",
        **info,
    }
    (args.out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta["by_label"]), meta["mean_overlap"], info)


if __name__ == "__main__":
    main()
