"""6.172 시험 강의 발화 → 서비스 발화 DB 입력용 JSONL (9.1 A안, 12-05 백-1 seed_transcript).

서비스에는 6.172 음성이 없어서, 시험셋 후보 검색 색인과 같은 한국어 발화 30초 조각을 백엔드
`test/tools/seed_transcript.py`가 실제 STT 저장 함수(`live/audio.py` `save_transcript_chunk`)로 넣는다.
그 함수가 받는 값이 조각마다 start_ms · end_ms · text라서 한 줄 = 조각 하나로 그 세 값을 준다.

- 글: `test_build.load_corpus`와 같은 글(한국어 변환본, 범위 맞춤으로 고친 근거 글이 있으면 그것).
  시험셋(test.jsonl) 후보 글과 같아야 서비스 검색이 시험셋 후보와 같은 조각을 본다.
- 시각: MIT OCW 조각에는 시각이 없어 `start_ms = (n-1) × 30000`, `end_ms = n × 30000`(n = T 번호).
  서비스 source_key가 `{stream}:{start_ms}`이므로 답변 인용(`answer_citations.start_ms`)에서
  `T{start_ms // 30000 + 1}`로 시험셋 근거 ID를 되찾는다(`evidence_id` 칸에도 그대로 둠).

출력(레포 루트에서): `--out` 폴더에 강의마다 `{lecture_id}.jsonl` + `meta.json`(줄 수 · sha256).
  python scripts/data/test_seed_transcript.py --out data/interim/test-6172/seed-transcript-v1
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_build import SYN, load_corpus, write_jsonl  # noqa: E402

CHUNK_MS = 30_000  # 백엔드 live/protocol.py CHUNK_MS
LECTURES = ("6.172_F18_L02", "6.172_F18_L06", "6.172_F18_L09", "6.172_F18_L11", "6.172_F18_L14")
_T = re.compile(r"_T(\d+)$")


def chunk_no(evidence_id: str) -> int:
    m = _T.search(evidence_id)
    if not m:
        raise ValueError(f"발화 조각 ID가 아님: {evidence_id}")
    return int(m.group(1))


def evidence_id_from_ms(lecture_id: str, start_ms: int) -> str:
    """서비스 조각 시각 → 시험셋 근거 ID(인용 대조용)."""
    if start_ms % CHUNK_MS:
        raise ValueError(f"30초 경계가 아님: {start_ms}")
    return f"{lecture_id}_T{start_ms // CHUNK_MS + 1:04d}"


def seed_rows(lecture_id: str, docs: dict[str, tuple[str, str]]) -> list[dict]:
    """강의 하나의 발화 조각(교안 제외) → T 번호 순 행. 번호가 1부터 빠짐없이 이어져야 한다."""
    ids = sorted((e for e in docs if _T.search(e)), key=chunk_no)
    nos = [chunk_no(e) for e in ids]
    if nos != list(range(1, len(nos) + 1)):
        raise ValueError(f"{lecture_id}: 발화 번호가 1부터 이어지지 않음")
    rows = []
    for e, n in zip(ids, nos, strict=True):
        text = docs[e][1].strip()
        if not text:
            raise ValueError(f"빈 발화: {e}")
        rows.append({"lecture_id": lecture_id, "evidence_id": e, "seq": n,
                     "start_ms": (n - 1) * CHUNK_MS, "end_ms": n * CHUNK_MS, "text": text})
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--synth", type=Path, default=SYN)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    corpus, _ = load_corpus(a.synth)
    meta = {"chunk_ms": CHUNK_MS, "time_rule": "start_ms = (T번호-1) × 30000, end_ms = T번호 × 30000",
            "text_source": "test_build.load_corpus (시험셋 후보 색인과 같은 한국어 발화)", "lectures": {}}
    for lec in LECTURES:
        rows = seed_rows(lec, corpus[lec])
        path = a.out / f"{lec}.jsonl"
        write_jsonl(path, rows)
        meta["lectures"][lec] = {"file": path.name, "rows": len(rows),
                                 "minutes": len(rows) * CHUNK_MS / 60000,
                                 "chars": sum(len(r["text"]) for r in rows),
                                 "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    meta["total_rows"] = sum(v["rows"] for v in meta["lectures"].values())
    (a.out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: (v["rows"] if isinstance(v, dict) and "rows" in v else v)
                      for k, v in meta["lectures"].items()}, ensure_ascii=False), meta["total_rows"])


if __name__ == "__main__":
    main()
