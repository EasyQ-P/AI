"""검증셋 1인 전수 검수(엑셀) 결과를 validation.jsonl에 반영한다 (설계서 3.3.4 검증셋 4단계 · 3.3.5).

- fixes: 채운 검수표(`검증480_검수표.xlsx`, 시트 '검수') → fixes.jsonl
  {eval_question_id, action(ok/relabel/drop), label, llm_label}.
  맞음 = ok, 틀림 + 올바른 라벨 = relabel, '제외'(맞음 · 틀림 모두) = drop.
  판정이 비었거나, 틀림인데 올바른 라벨이 비었거나 원래와 같거나, 맞음인데 다른 라벨을 적었으면 오류.
  올바른 라벨의 띄어쓰기 차이('근거부족' · '근거 부족')는 같은 값으로 본다.
- apply: validation.jsonl(ds-draft-N 또는 검색 후보가 붙은 rc-vN) + fixes.jsonl
  → 새 validation.jsonl + review_meta.json.
  모든 행에 검수 결과가 있어야 한다(전수 검수). 검수한 행은 label_source = LLM_HUMAN.
  라벨이 바뀌면 target도 바꾸고, 답변 가능이 아니게 된 행은 gold_evidence_ids = [].
  답변 가능으로 바뀐 행은 정답 근거를 아직 모르므로 gold_evidence_ids = []로 두고 meta의 needs_gold에 적는다.
  gold_in_candidates · candidates는 건드리지 않는다(정답 근거 표시 단계에서 채운다).

사용:
    uv run python scripts/data/val_review.py fixes --xlsx C:/Users/.../검증480_검수표.xlsx \
        --out data/interim/review/val-480/fixes.jsonl
    uv run python scripts/data/val_review.py apply --val data/easyq_search_rc-v1/validation.jsonl \
        --fixes data/interim/review/val-480/fixes.jsonl --out data/interim/review/val-480/rc-v1
"""

import argparse
import datetime as dt
import json
from collections import Counter
from pathlib import Path

SHEET = "검수"
COL_ID = "eval_question_id"
COL_LLM = "라벨(LLM)"
COL_JUDGE = "검수자1 (맞음/틀림)"
COL_FIX = "올바른 라벨"
DROP = "제외"
# 검수표의 한국어 라벨(띄어쓰기 제거) → 3.3.3 enum
KO_LABELS = {"답변가능": "ANSWERABLE", "근거부족": "INSUFFICIENT_EVIDENCE", "의견": "OPINION"}
MIN_ESCALATE = 300  # 설계 3.3.4 · 표 3.11: 검증셋 이관 대상 300 이상


def _norm(v) -> str:
    return "" if v is None else str(v).replace(" ", "").strip()


def read_sheet(xlsx: Path) -> list[dict]:
    from openpyxl import load_workbook

    ws = load_workbook(xlsx, read_only=True, data_only=True)[SHEET]
    it = ws.iter_rows(values_only=True)
    head = [None if h is None else str(h).strip() for h in next(it)]
    if missing := [c for c in (COL_ID, COL_LLM, COL_JUDGE, COL_FIX) if c not in head]:
        raise ValueError(f"검수표에 열이 없음: {missing}")
    rows = []
    for vals in it:
        cells = dict(zip(head, vals, strict=False))
        if cells.get(COL_ID):
            rows.append(cells)
    return rows


def to_fixes(rows: list[dict]) -> list[dict]:
    """검수표 행 → fixes. 문제가 있는 행은 모아서 한 번에 알린다."""
    out, bad = [], []
    for i, r in enumerate(rows, 2):  # 엑셀 행 번호(머리글 1행)
        qid = str(r[COL_ID])
        llm = KO_LABELS.get(_norm(r[COL_LLM]))
        judge, fix = _norm(r[COL_JUDGE]), _norm(r[COL_FIX])
        where = f"{i}행 {qid}"
        if llm is None:
            bad.append(f"{where}: 라벨(LLM) '{r[COL_LLM]}'을 모름")
            continue
        if fix == DROP:
            if judge not in ("맞음", "틀림"):
                bad.append(f"{where}: 제외인데 판정이 '{r[COL_JUDGE]}'")
                continue
            out.append({"eval_question_id": qid, "action": "drop", "label": None, "llm_label": llm})
        elif judge == "맞음":
            if fix and KO_LABELS.get(fix) != llm:
                bad.append(f"{where}: 맞음인데 올바른 라벨이 '{r[COL_FIX]}'")
                continue
            out.append({"eval_question_id": qid, "action": "ok", "label": llm, "llm_label": llm})
        elif judge == "틀림":
            new = KO_LABELS.get(fix)
            if new is None or new == llm:
                bad.append(f"{where}: 틀림인데 올바른 라벨이 '{r[COL_FIX] or ''}'")
                continue
            out.append({"eval_question_id": qid, "action": "relabel", "label": new, "llm_label": llm})
        else:
            bad.append(f"{where}: 판정이 '{r[COL_JUDGE] or ''}'")
    if dup := [k for k, n in Counter(f["eval_question_id"] for f in out).items() if n > 1]:
        bad.append(f"eval_question_id 중복: {dup[:5]}")
    if bad:
        raise ValueError(f"검수표 확인 필요 {len(bad)}건:\n" + "\n".join(bad))
    return out


def apply_fixes(val: list[dict], fixes: list[dict]) -> tuple[list[dict], dict]:
    by_id = {f["eval_question_id"]: f for f in fixes}
    ids = [r["eval_question_id"] for r in val]
    if missing := [i for i in ids if i not in by_id]:
        raise ValueError(f"검수 결과가 없는 검증 행 {len(missing)}개: {missing[:5]}")
    if extra := sorted(set(by_id) - set(ids)):
        raise ValueError(f"검증셋에 없는 검수 행 {len(extra)}개: {extra[:5]}")
    if diff := [r["eval_question_id"] for r in val if by_id[r["eval_question_id"]]["llm_label"] != r["label"]]:
        raise ValueError(f"검수표의 LLM 라벨이 검증셋 라벨과 다름 {len(diff)}개: {diff[:5]} (다른 파일을 검수한 것)")

    out, stats, changes, needs_gold, dropped = [], Counter(), Counter(), [], []
    for r in val:
        f = by_id[r["eval_question_id"]]
        if f["action"] == "drop":
            dropped.append(r["eval_question_id"])
            continue
        r = {**r, "label_source": "LLM_HUMAN"}
        if f["action"] == "relabel":
            old, new = r["label"], f["label"]
            r.update(label=new, target=int(new == "ANSWERABLE"))
            changes[f"{old}->{new}"] += 1
            # 답변 가능에서 바뀌면 정답 근거가 없고, 답변 가능으로 바뀌면 정답 근거를 아직 모른다.
            r["gold_evidence_ids"] = []
            if new == "ANSWERABLE":
                needs_gold.append(r["eval_question_id"])
        stats[f["action"]] += 1
        out.append(r)

    labels = Counter(r["label"] for r in out)
    escalate = len(out) - labels["ANSWERABLE"]
    meta = {
        "rows_in": len(val),
        "rows_out": len(out),
        "confirmed": stats["ok"],
        "relabeled": stats["relabel"],
        "dropped": dropped,
        "label_changes": dict(sorted(changes.items())),
        "by_label": dict(sorted(labels.items())),
        "escalate": escalate,
        "escalate_ok": escalate >= MIN_ESCALATE,
        "needs_gold": needs_gold,
    }
    return out, meta


def read_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fixes", help="채운 검수표 → fixes.jsonl")
    f.add_argument("--xlsx", type=Path, required=True)
    f.add_argument("--out", type=Path, required=True)
    a = sub.add_parser("apply", help="validation.jsonl + fixes.jsonl → 검수 반영본")
    a.add_argument("--val", type=Path, required=True)
    a.add_argument("--fixes", type=Path, required=True)
    a.add_argument("--out", type=Path, required=True, help="결과 폴더(validation.jsonl · review_meta.json)")
    args = ap.parse_args()

    if args.cmd == "fixes":
        rows = to_fixes(read_sheet(args.xlsx))
        write_jsonl(args.out, rows)
        print(f"{args.out}: {len(rows)}행 {dict(Counter(r['action'] for r in rows))}")
        return

    out, meta = apply_fixes(read_jsonl(args.val), read_jsonl(args.fixes))
    meta = {"created": dt.date.today().isoformat(), "val": str(args.val), "fixes": str(args.fixes), **meta}
    write_jsonl(args.out / "validation.jsonl", out)
    with open(args.out / "review_meta.json", "w", encoding="utf-8", newline="\n") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    if not meta["escalate_ok"]:
        raise SystemExit(f"이관 대상 {meta['escalate']} < {MIN_ESCALATE}")


if __name__ == "__main__":
    main()
