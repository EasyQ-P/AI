"""등록용 업로드 폴더 조립 (7.4.2 데이터셋 등록, 설계 3.3.3 · 3.3.5 · 3.3.4 평가용 교안 조각).

학과 서버(Python 3.9, 표준 라이브러리만)에서 돈다. AI Hub가 섞인 학습셋은 서버에만 있으므로 서버에서 조립한다.

- train.jsonl: --train 파일들을 차례로 합친다(예: ds-draft-5 train.jsonl + 한국어 교안 쌍 ko_pairs.jsonl).
  설계 3.3.3 학습 필드 순서로 맞추고, 빠진 label_reviewer1 · 2는 null로 넣는다. pair_id가 겹치면 멈춘다.
- validation.jsonl(· test.jsonl): 그대로 옮기되 dataset_version만 채운다.
- dataset_version: 모든 행에 --dataset-version(기본 = 폴더 이름). 등록 검사는 비어 있지 않은 문자열을 요구하고
  내용 해시에서는 이 칸을 뺀다. 서버가 정하는 등록 버전(ds-vN)과는 따로다.
- eval_reference_chunks.jsonl + meta.json: 평가용 교안 조각(es)에서 검증 · 시험 강좌의 조각만 남긴다.
  시험셋 없이 올리면 6.0001 조각만 남는다(검사: 조각의 강좌가 검증 · 시험 강좌여야 함). meta.json의
  match_criteria는 원본 그대로 둔다.
- build_info.json: 입력 · 건수 · AI Hub 포함 여부.
- 공개 데이터(SQuAD · AI Hub) 행의 course_id · lecture_id · question_type · has_english_term null은 고치지 않는다
  (등록 검사가 거부, 처리 방법은 ai-2 답 대기, 11-29).

사용(학과 서버):
    python3 scripts/data/make_upload.py --out /home/t26112/easyq-data/upload/ds-draft-6 \
        --train /home/t26112/easyq-data/upload/ds-draft-5/train.jsonl \
        --validation <최종 validation.jsonl> --eval-chunks <es>/eval_reference_chunks.jsonl --eval-meta <es>/meta.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

# 설계 3.3.3 표 3.9 순서(build_splits.TRAIN_FIELDS와 같음)
TRAIN_FIELDS = [
    "pair_id", "course_id", "lecture_id", "question_text", "evidence_text", "evidence_type", "evidence_id",
    "page_no", "start_ms", "end_ms", "label", "target", "label_source", "label_reviewer1", "label_reviewer2",
    "source", "question_source", "gen_method", "is_hard_negative", "contains_aihub", "split", "dataset_version",
    "question_lang", "evidence_lang", "question_type", "has_english_term",
]
OPTIONAL_NULL_FIELDS = ("label_reviewer1", "label_reviewer2")


def read_jsonl(path: Path) -> list:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows: list) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def course_of(lecture_id: str) -> str:
    return lecture_id.rsplit("_", 1)[0]


def train_rows(parts: list, version: str) -> list:
    out, seen = [], set()
    for rows in parts:
        for r in rows:
            missing = [f for f in TRAIN_FIELDS if f not in r and f not in OPTIONAL_NULL_FIELDS]
            if missing:
                raise ValueError(f"{r.get('pair_id')}: 학습 필드 없음 {missing}")
            if r["pair_id"] in seen:
                raise ValueError(f"pair_id 중복: {r['pair_id']}")
            seen.add(r["pair_id"])
            row = {f: r.get(f) for f in TRAIN_FIELDS}
            row["dataset_version"] = version
            out.append(row)
    return out


def eval_rows(rows: list, version: str, split: str) -> list:
    if bad := sorted({r.get("split") for r in rows} - {split}):
        raise ValueError(f"{split} 파일에 다른 split이 있음: {bad}")
    if any(isinstance(c, str) for r in rows for c in r.get("candidates") or []):
        raise ValueError(f"{split}: candidates가 ID 목록이다(val_gold.py final 결과를 준다)")
    return [{**r, "dataset_version": version} for r in rows]


def eval_chunks(chunks: list, courses: set) -> list:
    return [c for c in chunks if (c.get("course_id") or course_of(c["lecture_id"])) in courses]


def assemble(train_parts: list, validation: list, test: list | None, chunks: list, chunk_meta: dict,
             version: str) -> dict:
    train = train_rows(train_parts, version)
    val = eval_rows(validation, version, "VALIDATION")
    tst = eval_rows(test, version, "TEST") if test is not None else None
    eval_courses = {r["course_id"] for r in val + (tst or [])}
    train_courses = {r["course_id"] for r in train} - {None}
    if overlap := sorted(train_courses & eval_courses):
        raise ValueError(f"같은 강좌가 학습과 검증 · 시험에 모두 있음: {overlap}")
    kept = eval_chunks(chunks, eval_courses)
    if not kept:
        raise ValueError(f"평가용 교안 조각 중 검증 · 시험 강좌({sorted(eval_courses)}) 조각이 없음")
    meta = dict(chunk_meta)
    meta["counts"] = {"chunks": len(kept),
                      "by_course": dict(Counter(c.get("course_id") or course_of(c["lecture_id"]) for c in kept))}
    meta["filtered_from"] = {"chunks": len(chunks), "kept_courses": sorted(eval_courses)}
    return {"train": train, "validation": val, "test": tst, "chunks": kept, "chunk_meta": meta}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True, help="upload/ 아래 새 폴더(없거나 비어 있어야 함)")
    ap.add_argument("--train", type=Path, nargs="+", required=True)
    ap.add_argument("--validation", type=Path, required=True)
    ap.add_argument("--test", type=Path, default=None)
    ap.add_argument("--eval-chunks", type=Path, required=True)
    ap.add_argument("--eval-meta", type=Path, required=True)
    ap.add_argument("--dataset-version", default=None, help="행의 dataset_version(기본 = 폴더 이름)")
    args = ap.parse_args()

    out = args.out
    if out.exists() and any(out.iterdir()):
        sys.exit(f"{out}가 비어 있지 않다(덮어쓰지 않는다)")
    version = args.dataset_version or out.name
    built = assemble([read_jsonl(p) for p in args.train], read_jsonl(args.validation),
                     read_jsonl(args.test) if args.test else None, read_jsonl(args.eval_chunks),
                     json.loads(args.eval_meta.read_text(encoding="utf-8")), version)
    out.mkdir(parents=True, exist_ok=True)
    write_jsonl(out / "train.jsonl", built["train"])
    write_jsonl(out / "validation.jsonl", built["validation"])
    if built["test"] is not None:
        write_jsonl(out / "test.jsonl", built["test"])
    write_jsonl(out / "eval_reference_chunks.jsonl", built["chunks"])
    (out / "meta.json").write_text(json.dumps(built["chunk_meta"], ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8")
    train = built["train"]
    public_nulls = sum(1 for r in train if r["source"] in ("SQUAD", "AIHUB") and r["course_id"] is None)
    info = {
        "dataset_version": version,
        "inputs": {"train": [str(p) for p in args.train], "validation": str(args.validation),
                   "test": str(args.test) if args.test else None,
                   "eval_chunks": str(args.eval_chunks), "eval_meta": str(args.eval_meta)},
        "contains_aihub": any(r["contains_aihub"] for r in train),
        "train": {"rows": len(train), "by_label": dict(Counter(r["label"] for r in train)),
                  "by_source": dict(Counter(r["source"] for r in train)),
                  "by_evidence_lang": dict(Counter(r["evidence_lang"] for r in train))},
        "validation": {"rows": len(built["validation"]),
                       "by_label": dict(Counter(r["label"] for r in built["validation"]))},
        "test": {"rows": len(built["test"])} if built["test"] is not None else None,
        "eval_chunks": built["chunk_meta"]["counts"],
        "pending": ([f"공개 데이터 {public_nulls}행의 course_id 등 null(등록 검사 거부, ai-2 답 대기)"]
                    if public_nulls else []),
    }
    (out / "build_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False, indent=2))
    if info["contains_aihub"]:
        print("AI Hub 포함: 이 폴더는 학과 서버 밖으로 옮기지 않는다.")


if __name__ == "__main__":
    main()
