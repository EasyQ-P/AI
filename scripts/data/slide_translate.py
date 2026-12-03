"""영어 교안 조각 한국어 번역 배치 준비 · 400토큰 검사 · 한국어 교안 쌍 만들기 (ds-v2, 2026-11-28 결정).

결정: `docs/notes/학습교안_한국어쌍_결정.md`. 영어 교안 쌍은 그대로 두고 한국어 교안 쌍을 **추가**한다
(합성 쌍 + 어려운 오답 쌍 모두, 학습셋의 OCW 교안 조각 전부). 프롬프트 `prompts/slides_ko_v1.md`.
LLM 호출은 이 스크립트 밖에서 한다(Sonnet, synth_batch.py와 같은 방식).

- prepare: 학습셋에서 OCW 교안 조각(서로 다른 evidence_id)을 모아 배치 입력을 만든다.
  input.jsonl {evidence_id, lecture_id, course_id, page_no, evidence_text, en_tokens},
  max_chars는 --max-chars를 줄 때만 붙는다(기본 없음),
  parts/in_NN.jsonl(묶음), meta.json, TASK.md. 이미 input.jsonl이 있으면 멈춘다.
- check: output.jsonl(+ 다시 번역한 retry_out*.jsonl, 뒤 파일이 이김)을 검사한다.
  빠짐 · 중복 · 모르는 ID · 빈 번역 · 한글 없음(번역 안 됨)은 오류.
  **bge 토큰 400 초과는 오류**이고, 그 조각만 retry.jsonl(더 작은 max_chars)로 다시 번역할 입력을 만든다.
  토큰이 원문의 0.5배 미만 · 1.6배 초과면 내용 빠짐 · 덧붙임 의심으로 check.json에 적는다(오류는 아님, 사람이 확인).
- build: 검사를 통과한 번역으로 한국어 교안 쌍(ko_pairs.jsonl)을 만든다. 학습셋의 OCW 교안 쌍마다
  pair_id · evidence_id 끝에 ':ko', evidence_text = 번역본, evidence_lang = ko. 나머지 필드(라벨 등)는 그대로.
  ds-v2 = (서버의) ds-v1 train.jsonl + ko_pairs.jsonl. AI Hub가 없으므로 PC에서 만들어 올린다.
- prepare-chunks: 평가용 교안 조각 파일(es)에서 고른 강의 조각만 번역 입력으로(시험셋 6.172 교안, --lectures).
- redo: 고른 조각만 상한 없이 다시 번역할 입력(redo.jsonl)을 만든다(--ids, --reason). 출력은 retry_outN.jsonl로
  써서 check가 앞 번역을 덮게 한다. 상한 때문에 표현을 줄였거나 규칙을 어긴 조각을 고칠 때 쓴다.
- sample: 사람 확인표(엑셀). 무작위 조각 n개 + 어려운 오답 쌍 m개(질문 · 영어 원문 · 번역을 나란히).
  어려운 오답의 '답 없음'은 영어 원문으로 재확인한 것이라 번역본에서 답이 생기지 않았는지 본다.

사용:
    uv run python scripts/data/slide_translate.py prepare --train data/processed/ds-draft-4/train.jsonl
    (Sonnet: parts/in_NN.jsonl → parts/out_NN.jsonl, 다 끝나면 cat parts/out_*.jsonl > output.jsonl)
    uv run python scripts/data/slide_translate.py check
    (retry.jsonl이 생기면 Sonnet: retry.jsonl → retry_out1.jsonl, 다시 check)
    uv run python scripts/data/slide_translate.py sample
    uv run python scripts/data/slide_translate.py build --train data/processed/ds-draft-4/train.jsonl
배치 폴더: data/interim/synth/<batch>/ (커밋 금지)
"""

import argparse
import datetime as dt
import json
import random
import re
from collections import Counter
from pathlib import Path

PROMPT = "slides_ko_v1"
DEFAULT_BATCH = "train-slides-ko-v1"
SYNTH_DIR = Path("data/interim/synth")
TOKENIZER = "BAAI/bge-reranker-v2-m3"
MAX_TOKENS = 400  # slides-v4 · 근거 길이 통일(11-27)
# 처음 배치는 모든 조각에 650자 상한을 줬다(한국어 1토큰 ≈ 1.74~1.95자 실측 기준). 그런데 코드 · 표 · 영어가
# 많은 조각은 같은 400토큰이라도 글자가 훨씬 많아, 상한에 맞추느라 표현을 줄이는 일이 생겼다(11-28 train-slides-ko-v1).
# 그래서 기본은 상한을 주지 않고(원문보다 늘이지만 않게) 400토큰 검사로만 막는다. 넘친 조각에만 그 번역의
# 글자/토큰 비율로 계산한 상한을 붙여 다시 번역한다(check → retry.jsonl).
DEFAULT_MAX_CHARS = None
RETRY_TARGET_TOKENS = 380  # 다시 번역할 때 목표(400보다 조금 낮게)
LOW_RATIO, HIGH_RATIO = 0.5, 1.6
HANGUL_RE = re.compile(r"[가-힣]")
LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")
KO_SUFFIX = ":ko"

TASK = """# 묶음 작업 지시 ({batch}, 교안 번역)
입력 파일 parts/in_NN.jsonl(다시 번역이면 retry.jsonl)의 각 줄(영어 교안 조각 하나)마다
scripts/data/prompts/{prompt}.md 규칙대로 번역해 출력 한 줄을 parts/out_NN.jsonl(다시 번역이면 retry_outN.jsonl)에 쓴다.
입력과 같은 순서, 같은 줄 수. 출력: {{"evidence_id": ..., "ko_text": ...}}
- 줄에 max_chars가 있으면 넘기지 않는다. 없으면 원문보다 늘이지만 않는다. 내용을 더하거나 빼지 않는다.
- 코드 · 수식 · 표는 그대로 둔다. 영어 용어는 설계서 3.2.2 기준.
"""


def read_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def write_json(path: Path, value: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(value, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


class TokenCounter:
    def __init__(self, name_or_path: str = TOKENIZER):
        from tokenizers import Tokenizer

        p = Path(name_or_path)
        if p.is_dir():
            p = p / "tokenizer.json"
        self.tok = Tokenizer.from_file(str(p)) if p.is_file() else Tokenizer.from_pretrained(name_or_path)

    def count(self, text: str) -> int:
        return len(self.tok.encode(text, add_special_tokens=False).ids)


def slide_pairs(train: list[dict]) -> list[dict]:
    """번역 대상: 학습셋의 OCW 교안 쌍(합성 · 어려운 오답 모두). 이미 번역 쌍이 섞여 있으면 멈춘다."""
    if any(r["pair_id"].endswith(KO_SUFFIX) for r in train):
        raise ValueError("학습셋에 이미 한국어 교안 쌍(':ko')이 있음. ds-v1 train.jsonl을 준다")
    return [r for r in train if r["source"] == "MIT_OCW" and r["evidence_type"] == "DOCUMENT"]


# ---------------------------------------------------------------- prepare

def make_inputs(train: list[dict], count, max_chars: int | None = DEFAULT_MAX_CHARS) -> list[dict]:
    seen: dict[str, dict] = {}
    for r in slide_pairs(train):
        e = seen.get(r["evidence_id"])
        if e is None:
            seen[r["evidence_id"]] = {
                "evidence_id": r["evidence_id"], "lecture_id": r["lecture_id"], "course_id": r["course_id"],
                "page_no": r["page_no"], "evidence_text": r["evidence_text"], "en_tokens": count(r["evidence_text"]),
            }
            if max_chars:
                seen[r["evidence_id"]]["max_chars"] = max_chars
        elif e["evidence_text"] != r["evidence_text"]:
            raise ValueError(f"같은 evidence_id인데 본문이 다름: {r['evidence_id']}")
    return list(seen.values())


def prepare(train_path: Path, batch: Path, part_size: int, max_chars: int | None, tokenizer: str) -> dict:
    if (batch / "input.jsonl").exists():
        raise FileExistsError(f"{batch}/input.jsonl이 이미 있음(진행 중인 배치일 수 있어 덮어쓰지 않는다)")
    train = read_jsonl(train_path)
    rows = make_inputs(train, TokenCounter(tokenizer).count, max_chars)
    write_jsonl(batch / "input.jsonl", rows)
    parts = [rows[i:i + part_size] for i in range(0, len(rows), part_size)]
    for k, part in enumerate(parts, 1):
        write_jsonl(batch / "parts" / f"in_{k:02d}.jsonl", part)
    (batch / "TASK.md").write_text(TASK.format(batch=batch.name, prompt=PROMPT), encoding="utf-8", newline="\n")
    pairs = slide_pairs(train)
    meta = {
        "batch_id": batch.name, "created": dt.date.today().isoformat(), "prompt": PROMPT, "train": str(train_path),
        "tokenizer": tokenizer, "max_tokens": MAX_TOKENS, "max_chars": max_chars,
        "chunks": len(rows), "parts": len(parts),
        "pairs": len(pairs), "hard_negative_pairs": sum(bool(r["is_hard_negative"]) for r in pairs),
        "en_tokens": {"sum": sum(r["en_tokens"] for r in rows), "max": max(r["en_tokens"] for r in rows),
                      "over_350": sum(r["en_tokens"] > 350 for r in rows)},
    }
    write_json(batch / "meta.json", meta)
    return meta


def inputs_from_chunks(chunks: list[dict], lectures: list[str], count) -> list[dict]:
    """평가용 교안 조각 파일(es, eval_reference_chunks.jsonl)에서 고른 강의 조각만 번역 입력으로.

    시험셋 6.172 교안 번역용(11-28 ai-2 회신: 시험 교안만 한국어). evidence_id = source_key.
    """
    want = set(lectures)
    rows = [{"evidence_id": c["source_key"], "lecture_id": c["lecture_id"],
             "course_id": c.get("course_id") or c["lecture_id"].rsplit("_", 1)[0], "page_no": c["page_no"],
             "evidence_text": c["text"], "en_tokens": count(c["text"])}
            for c in chunks if c["lecture_id"] in want]
    if missing := sorted(want - {r["lecture_id"] for r in rows}):
        raise ValueError(f"조각이 없는 강의: {missing}")
    if dup := [k for k, n in Counter(r["evidence_id"] for r in rows).items() if n > 1]:
        raise ValueError(f"source_key 중복: {dup[:5]}")
    return rows


def prepare_chunks(chunks_path: Path, lectures: list[str], batch: Path, part_size: int, tokenizer: str) -> dict:
    if (batch / "input.jsonl").exists():
        raise FileExistsError(f"{batch}/input.jsonl이 이미 있음(진행 중인 배치일 수 있어 덮어쓰지 않는다)")
    rows = inputs_from_chunks(read_jsonl(chunks_path), lectures, TokenCounter(tokenizer).count)
    write_jsonl(batch / "input.jsonl", rows)
    parts = [rows[i:i + part_size] for i in range(0, len(rows), part_size)]
    for k, part in enumerate(parts, 1):
        write_jsonl(batch / "parts" / f"in_{k:02d}.jsonl", part)
    (batch / "TASK.md").write_text(TASK.format(batch=batch.name, prompt=PROMPT), encoding="utf-8", newline="\n")
    meta = {
        "batch_id": batch.name, "created": dt.date.today().isoformat(), "prompt": PROMPT,
        "chunks_file": str(chunks_path), "lectures": lectures, "tokenizer": tokenizer, "max_tokens": MAX_TOKENS,
        "chunks": len(rows), "parts": len(parts), "by_lecture": dict(Counter(r["lecture_id"] for r in rows)),
        "en_tokens": {"sum": sum(r["en_tokens"] for r in rows), "max": max(r["en_tokens"] for r in rows),
                      "over_350": sum(r["en_tokens"] > 350 for r in rows)},
    }
    write_json(batch / "meta.json", meta)
    return meta


# ---------------------------------------------------------------- check

def output_files(batch: Path) -> list[Path]:
    """output.jsonl 다음에 retry_out*.jsonl을 번호 순으로(뒤 파일이 앞 번역을 덮는다)."""
    retries = sorted(batch.glob("retry_out*.jsonl"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    return [batch / "output.jsonl", *retries]


def merge_outputs(files: list[list[dict]], inputs: list[dict]) -> tuple[dict[str, str], list[str]]:
    known = {r["evidence_id"] for r in inputs}
    merged: dict[str, str] = {}
    errors = []
    for n, rows in enumerate(files):
        ids = Counter(r.get("evidence_id") for r in rows)
        errors += [f"파일 {n}: 중복 {i}" for i, c in ids.items() if c > 1]
        errors += [f"파일 {n}: 모르는 ID {i}" for i in ids if i not in known]
        for r in rows:
            if r.get("evidence_id") in known:
                merged[r["evidence_id"]] = r.get("ko_text") or ""
    return merged, errors


def check_translations(inputs: list[dict], merged: dict[str, str], count) -> dict:
    errors, over, suspicious, tokens = [], [], [], {}
    for r in inputs:
        i = r["evidence_id"]
        ko = merged.get(i)
        if ko is None:
            errors.append(f"번역 없음 {i}")
            continue
        if not ko.strip():
            errors.append(f"빈 번역 {i}")
            continue
        if not HANGUL_RE.search(ko) and len(LATIN_WORD_RE.findall(r["evidence_text"])) >= 5:
            errors.append(f"한글 없음(번역 안 됨) {i}")
        n = count(ko)
        tokens[i] = n
        if n > MAX_TOKENS:
            over.append({**r, "max_chars": max(50, len(ko) * RETRY_TARGET_TOKENS // n),
                         "retry_reason": f"{n}토큰 > {MAX_TOKENS}", "prev_ko_text": ko})
        ratio = n / max(r["en_tokens"], 1)
        if ratio < LOW_RATIO or ratio > HIGH_RATIO:
            suspicious.append({"evidence_id": i, "en_tokens": r["en_tokens"], "ko_tokens": n, "ratio": round(ratio, 2)})
    vals = list(tokens.values())
    return {
        "chunks": len(inputs), "translated": len(vals), "errors": errors,
        "over_400": [o["evidence_id"] for o in over], "retry": over,
        "length_suspicious": suspicious,
        "ko_tokens": {"sum": sum(vals), "max": max(vals, default=0), "over_350": sum(v > 350 for v in vals)},
        "ok": not errors and not over,
    }


def check(batch: Path, tokenizer: str) -> dict:
    inputs = read_jsonl(batch / "input.jsonl")
    files = [read_jsonl(p) for p in output_files(batch) if p.exists()]
    if not files:
        raise FileNotFoundError(f"{batch}/output.jsonl이 없음")
    merged, errors = merge_outputs(files, inputs)
    result = check_translations(inputs, merged, TokenCounter(tokenizer).count)
    result["errors"] = errors + result["errors"]
    result["ok"] = result["ok"] and not errors
    retry = result.pop("retry")
    if retry:
        write_jsonl(batch / "retry.jsonl", retry)
    elif (batch / "retry.jsonl").exists():
        (batch / "retry.jsonl").unlink()  # 다 맞췄으면 옛 다시 번역 입력을 치운다
    result["checked"] = dt.datetime.now().isoformat(timespec="seconds")
    result["files"] = [str(p) for p in output_files(batch) if p.exists()]
    write_json(batch / "check.json", result)
    return result


def redo(batch: Path, ids: list[str], reason: str) -> dict:
    inputs = {r["evidence_id"]: r for r in read_jsonl(batch / "input.jsonl")}
    if missing := [i for i in ids if i not in inputs]:
        raise ValueError(f"입력에 없는 ID: {missing}")
    rows = []
    for i in dict.fromkeys(ids):  # 순서 유지, 중복 제거
        r = {k: v for k, v in inputs[i].items() if k != "max_chars"}
        rows.append({**r, "retry_reason": reason})
    write_jsonl(batch / "redo.jsonl", rows)
    return {"redo": len(rows), "file": str(batch / "redo.jsonl")}


# ---------------------------------------------------------------- build · sample

def ko_pairs(train: list[dict], merged: dict[str, str]) -> list[dict]:
    out = []
    for r in slide_pairs(train):
        ko = merged.get(r["evidence_id"])
        if ko is None:
            raise ValueError(f"번역 없음: {r['evidence_id']}")
        out.append({**r, "pair_id": r["pair_id"] + KO_SUFFIX, "evidence_id": r["evidence_id"] + KO_SUFFIX,
                    "evidence_text": ko, "evidence_lang": "ko"})
    return out


def build(train_path: Path, batch: Path, tokenizer: str) -> dict:
    result = check(batch, tokenizer)
    if not result["ok"]:
        n_err, n_over = len(result["errors"]), len(result["over_400"])
        raise SystemExit(f"검사 통과 전에는 만들지 않는다: 오류 {n_err} · 400 초과 {n_over}")
    inputs = read_jsonl(batch / "input.jsonl")
    merged, _ = merge_outputs([read_jsonl(p) for p in output_files(batch) if p.exists()], inputs)
    train = read_jsonl(train_path)
    out = ko_pairs(train, merged)
    write_jsonl(batch / "ko_pairs.jsonl", out)
    meta = {"built": dt.datetime.now().isoformat(timespec="seconds"), "train": str(train_path), "pairs": len(out),
            "by_label": dict(Counter(r["label"] for r in out)),
            "hard_negative": sum(bool(r["is_hard_negative"]) for r in out),
            "train_rows_after_add": len(train) + len(out)}
    write_json(batch / "ko_pairs_meta.json", meta)
    return meta


def sample(train_path: Path, batch: Path, n: int, m: int, seed: int, include: list | None = None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    path = batch / "sample_review.xlsx"
    if path.exists():
        raise FileExistsError(f"{path}가 이미 있음(사람이 채운 파일일 수 있어 덮어쓰지 않는다)")
    inputs = {r["evidence_id"]: r for r in read_jsonl(batch / "input.jsonl")}
    merged, _ = merge_outputs([read_jsonl(p) for p in output_files(batch) if p.exists()], list(inputs.values()))
    rng = random.Random(seed)
    include = [i for i in dict.fromkeys(include or []) if i in merged]
    chunks = rng.sample(sorted(set(merged) - set(include)), min(n, len(merged) - len(include)))
    hn = [r for r in slide_pairs(read_jsonl(train_path)) if r["is_hard_negative"] and r["evidence_id"] in merged]
    hn = rng.sample(hn, min(m, len(hn)))
    wb = Workbook()
    ws = wb.active
    ws.title = "확인"
    head = ["구분", "evidence_id", "질문(어려운 오답만)", "영어 원문", "한국어 번역", "판정(O/X)", "메모"]
    ws.append(head)
    for i in include:  # 작업자가 애매하다고 보고했거나 내용이 바뀌었을 수 있는 조각
        ws.append(["지정", i, None, inputs[i]["evidence_text"], merged[i], None, None])
    for i in chunks:
        ws.append(["번역", i, None, inputs[i]["evidence_text"], merged[i], None, None])
    for r in hn:
        ws.append(["어려운 오답", r["evidence_id"], r["question_text"], inputs[r["evidence_id"]]["evidence_text"],
                   merged[r["evidence_id"]], None, None])
    for col, width in zip("ABCDEFG", (10, 16, 30, 60, 60, 9, 25), strict=True):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "D2"
    guide = wb.create_sheet("안내")
    for line in [
        "[지정] 번역 작업자가 애매하다고 보고했거나 줄이면서 단어가 빠졌을 수 있는 조각. 기준은 [번역]과 같다.",
        "[번역] 원문과 내용이 같으면 O. 내용이 빠졌거나 덧붙었거나 뜻이 바뀌었으면 X.",
        "[어려운 오답] 번역본만 보고 질문에 답할 수 없으면 O(근거 부족 유지). 번역 때문에 답이 생겼으면 X.",
        "용어: 코드 · 함수 이름, 약어 · 기호, 고유명사, input/output만 영어(설계 3.2.2).",
        "코드 · 수식은 그대로여야 한다.",
    ]:
        guide.append([line])
    guide.column_dimensions["A"].width = 110
    wb.save(path)
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "prepare-chunks", "check", "build", "sample", "redo"):
        p = sub.add_parser(name)
        p.add_argument("--batch", default=DEFAULT_BATCH, help="data/interim/synth 아래 배치 이름")
        p.add_argument("--tokenizer", default=TOKENIZER)
        if name in ("prepare", "build", "sample"):
            p.add_argument("--train", type=Path, default=Path("data/processed/ds-draft-4/train.jsonl"))
        if name == "prepare":
            p.add_argument("--part-size", type=int, default=50)
            p.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
        if name == "prepare-chunks":
            p.add_argument("--chunks", type=Path, required=True, help="eval_reference_chunks.jsonl(es)")
            p.add_argument("--lectures", nargs="+", required=True)
            p.add_argument("--part-size", type=int, default=50)
        if name == "redo":
            p.add_argument("--ids", nargs="+", required=True)
            p.add_argument("--reason", required=True)
        if name == "sample":
            p.add_argument("--n", type=int, default=30)
            p.add_argument("--hn", type=int, default=20)
            p.add_argument("--include", nargs="*", default=[], help="꼭 넣을 evidence_id(작업자 보고 등)")
            p.add_argument("--seed", type=int, default=20261128)
    args = ap.parse_args()
    batch = SYNTH_DIR / args.batch

    if args.cmd == "prepare":
        result = prepare(args.train, batch, args.part_size, args.max_chars, args.tokenizer)
    elif args.cmd == "prepare-chunks":
        result = prepare_chunks(args.chunks, args.lectures, batch, args.part_size, args.tokenizer)
    elif args.cmd == "check":
        result = check(batch, args.tokenizer)
        result = {k: v for k, v in result.items() if k != "length_suspicious"} | {
            "length_suspicious": len(result["length_suspicious"])}
    elif args.cmd == "redo":
        result = redo(batch, args.ids, args.reason)
    elif args.cmd == "build":
        result = build(args.train, batch, args.tokenizer)
    else:
        result = {"sample": str(sample(args.train, batch, args.n, args.hn, args.seed, args.include))}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.cmd == "check" and not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
