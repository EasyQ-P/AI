"""베이스라인 ①(SIMILARITY) · ③(SONNET_ONLY) 점수 파일 만들기 — 로컬 PC 전용(design-changes 18번).

학과 서버에는 외부 API 키를 두지 않으므로 ①③ 점수는 로컬에서 계산해 파일로 올리고,
학과 서버 평가 작업(7.4.12 baseline_scores_path)이 판정 모델과 같은 코드 · 규칙으로 ROC-AUC · τ · τ_LLM을 낸다.
점수 파일에는 질문 번호 · 근거 번호와 점수만 들어간다(원문 없음). 형식: easyq-baseline-scores-v1.

입력: 등록된 데이터셋의 validation.jsonl · test.jsonl(학과 서버 datasets/ds-vN에서 받은 것).
AI Hub 행(source = AIHUB)이 하나라도 있으면 외부 API로 보내지 않고 멈춘다.

① similarity: Gemini 임베딩(retrieval.GeminiEmbedder, 질문 RETRIEVAL_QUERY · 근거 RETRIEVAL_DOCUMENT, 768차원)
   코사인 유사도를 후보마다 낸다. 임베딩은 캐시 파일에 남겨 다시 돌리면 API를 부르지 않는다.
③ 서비스 LLM_ONLY와 같은 요청(retrieval.prompts LLM_ONLY_V1, max_tokens 300, effort low)을 Message Batches로 보낸다.
   sonnet-prepare(요청 파일만, 비용 없음) → sonnet-submit(배치 생성, 비용 발생) → sonnet-collect(결과 → 점수).
   서비스가 이관하는 응답(해석 실패 · 거절 · 고른 근거 없음 · 오류)은 null로 남긴다.

사용(로컬, 키는 환경 변수 GEMINI_API_KEY · ANTHROPIC_API_KEY. 명령줄에 넣지 않는다):
    uv run --with google-genai python scripts/eval/baseline_scores.py similarity \
        --dataset-dir data/local/ds-v2 --val-version val-v1 --test-version test-v1 --out data/local/baselines.json
    uv run python scripts/eval/baseline_scores.py sonnet-prepare --dataset-dir data/local/ds-v2 \
        --batch-dir data/local/sonnet-batch
    uv run --with anthropic python scripts/eval/baseline_scores.py sonnet-submit --batch-dir data/local/sonnet-batch
    uv run --with anthropic python scripts/eval/baseline_scores.py sonnet-collect --batch-dir data/local/sonnet-batch \
        --val-version val-v1 --test-version test-v1 --out data/local/baselines.json
"""

import argparse
import json
import math
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "retrieval" / "src"))

from retrieval.prompts import LLM_ONLY_V1  # noqa: E402

FORMAT = "easyq-baseline-scores-v1"
SPLITS = (("validation", "validation.jsonl", "v"), ("test", "test.jsonl", "t"))
LLM_MODEL = "claude-sonnet-5-5"
LLM_MAX_TOKENS = 300                 # 서비스 LLM_ONLY와 같게(backend worker qa.py)
LLM_OUTPUT_CONFIG = {"effort": "low"}  # 서비스 LLM_ONLY와 같게(backend worker llm.py)
EMBED_MODEL = "gemini-embedding-2"
EMBED_DIM = 768


# ---- 입력 ------------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def question_id(row: dict, index: int) -> str:
    """학습서버 평가(modules.evaluate.load_rows)와 같은 규칙."""
    return str(row.get("eval_question_id") or f"row-{index + 1}")


def candidates(row: dict) -> list[dict]:
    """후보를 rank 순서로(서비스가 판정에 넘기는 순서). rank가 없으면 파일 순서."""
    cands = list(row.get("candidates") or [])
    if all("rank" in c for c in cands):
        cands.sort(key=lambda c: c["rank"])
    return cands


def load_splits(dataset_dir: Path) -> dict[str, list[dict]]:
    out = {}
    for split, file_name, _ in SPLITS:
        rows = read_jsonl(dataset_dir / file_name)
        aihub = sum(1 for r in rows if str(r.get("source", "")).strip().upper() == "AIHUB")
        if aihub:
            raise SystemExit(f"{file_name}: AI Hub 행 {aihub}개 — 외부 API로 보낼 수 없어 멈춘다")
        out[split] = rows
    return out


# ---- 점수 파일 ----------------------------------------------------------------------------


def merge_section(out_path: Path, val_version: str, test_version: str, evaluator: str, section: dict) -> None:
    """점수 파일에 평가자 한 칸을 넣는다(다른 평가자 칸은 그대로). 버전이 다르면 멈춘다."""
    data = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}
    if data:
        if data.get("format") != FORMAT:
            raise SystemExit(f"{out_path}: 형식이 {FORMAT}이 아님")
        if (data.get("validation_set_version"), data.get("test_set_version")) != (val_version, test_version):
            raise SystemExit(f"{out_path}: 다른 검증 · 시험셋 버전의 파일")
    data.update(format=FORMAT, validation_set_version=val_version, test_set_version=test_version)
    data[evaluator] = section
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out_path)


# ---- ① 유사도 ------------------------------------------------------------------------------


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb) if na and nb else 0.0


def similarity_section(splits: dict[str, list[dict]], embed: Callable[[list[str], str], list]) -> dict:
    """embed(texts, "query" | "document") → 벡터 목록. 후보마다 코사인 유사도."""
    section = {}
    for split, rows in splits.items():
        questions = [r["question_text"] for r in rows]
        texts = sorted({c["evidence_text"] for r in rows for c in candidates(r)})
        q_vecs = embed(questions, "query")
        d_vecs = dict(zip(texts, embed(texts, "document"), strict=True))
        section[split] = {
            question_id(r, i): {str(c.get("evidence_id", k)): round(cosine(q_vecs[i], d_vecs[c["evidence_text"]]), 6)
                                for k, c in enumerate(r.get("candidates") or [])}
            for i, r in enumerate(rows)
        }
    return section


def cmd_similarity(args: argparse.Namespace) -> None:
    from retrieval.embedding import CachedEmbedder, GeminiEmbedder

    splits = load_splits(args.dataset_dir)
    embedder = CachedEmbedder(GeminiEmbedder(model=args.model, dim=args.dim), args.cache)
    section = similarity_section(splits, embedder.embed)
    section["config"] = {"embedding_model": args.model, "dimensions": args.dim,
                         "task_types": {"question": "RETRIEVAL_QUERY", "evidence": "RETRIEVAL_DOCUMENT"}}
    merge_section(args.out, args.val_version, args.test_version, "SIMILARITY", section)
    print("SIMILARITY:", {s: len(r) for s, r in splits.items()}, "->", args.out)


# ---- ③ Sonnet 단독 -------------------------------------------------------------------------


def sonnet_requests(splits: dict[str, list[dict]], model: str) -> tuple[list[dict], dict]:
    """(배치 요청 목록, custom_id → [분할, 질문 번호, 후보 수]). 후보 없는 질문은 보내지 않는다(서비스도 이관)."""
    requests, index = [], {}
    for split, _, prefix in SPLITS:
        for i, row in enumerate(splits[split]):
            cands = candidates(row)
            if not cands:
                continue
            custom_id = f"{prefix}{i:05d}"
            prompt = LLM_ONLY_V1.build(row["question_text"], [(c.get("evidence_type", ""), c["evidence_text"])
                                                              for c in cands])
            requests.append({"custom_id": custom_id, "params": {
                "model": model, "max_tokens": LLM_MAX_TOKENS, "system": LLM_ONLY_V1.system,
                "output_config": LLM_OUTPUT_CONFIG, "messages": [{"role": "user", "content": prompt}]}})
            index[custom_id] = [split, question_id(row, i), len(cands)]
    return requests, index


def sonnet_score(text: str | None, stop_reason: str | None, n_candidates: int) -> float | None:
    """서비스 LLM_ONLY와 같은 해석. 서비스가 이관하는 경우(해석 실패 · 거절 · 고른 근거 없음)는 None."""
    if text is None or stop_reason == "refusal":
        return None
    try:
        score, positions = LLM_ONLY_V1.parse(text, n_candidates)
    except ValueError:
        return None
    return score if positions else None


def cmd_sonnet_prepare(args: argparse.Namespace) -> None:
    splits = load_splits(args.dataset_dir)
    requests, index = sonnet_requests(splits, args.model)
    args.batch_dir.mkdir(parents=True, exist_ok=True)
    with open(args.batch_dir / "requests.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for r in requests:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    chars = sum(len(r["params"]["system"]) + len(r["params"]["messages"][0]["content"]) for r in requests)
    meta = {"model": args.model, "llm_prompt_version": LLM_ONLY_V1.version, "max_tokens": LLM_MAX_TOKENS,
            "output_config": LLM_OUTPUT_CONFIG, "requests": len(requests), "prompt_chars": chars, "index": index}
    (args.batch_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(f"requests {len(requests)} (prompt chars {chars:,}) -> {args.batch_dir} (아직 API 호출 없음)")


def cmd_sonnet_submit(args: argparse.Namespace) -> None:
    import anthropic

    meta_path = args.batch_dir / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("batch_id"):
        raise SystemExit(f"이미 제출함: {meta['batch_id']} (다시 내려면 meta.json의 batch_id를 지운다)")
    requests = read_jsonl(args.batch_dir / "requests.jsonl")
    batch = anthropic.Anthropic().messages.batches.create(requests=requests)
    meta["batch_id"] = batch.id
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(f"batch {batch.id}: {batch.processing_status}, requests {len(requests)}")


def collect_section(results: dict[str, tuple[str | None, str | None]], index: dict) -> tuple[dict, dict]:
    """custom_id → (응답 텍스트 | None, stop_reason) → 분할별 {질문 번호: 점수 | None}, 집계."""
    section: dict = {split: {} for split, _, _ in SPLITS}
    counts = {"scored": 0, "escalated": 0, "missing": 0}
    for custom_id, (split, qid, n) in index.items():
        if custom_id not in results:
            counts["missing"] += 1
            section[split][qid] = None
            continue
        score = sonnet_score(*results[custom_id], n)
        counts["scored" if score is not None else "escalated"] += 1
        section[split][qid] = score
    return section, counts


def cmd_sonnet_collect(args: argparse.Namespace) -> None:
    import anthropic

    meta = json.loads((args.batch_dir / "meta.json").read_text(encoding="utf-8"))
    client = anthropic.Anthropic()
    batch = client.messages.batches.retrieve(meta["batch_id"])
    if batch.processing_status != "ended":
        print(f"batch {batch.id}: {batch.processing_status}, processing {batch.request_counts.processing}")
        return
    results: dict[str, tuple[str | None, str | None]] = {}
    for item in client.messages.batches.results(batch.id):
        if item.result.type == "succeeded":
            message = item.result.message
            text = "".join(b.text for b in message.content if b.type == "text")
            results[item.custom_id] = (text, message.stop_reason)
        else:
            results[item.custom_id] = (None, item.result.type)
    section, counts = collect_section(results, meta["index"])
    section["config"] = {"llm_model_id": meta["model"], "llm_prompt_version": meta["llm_prompt_version"],
                         "max_tokens": meta["max_tokens"], "output_config": meta["output_config"],
                         "batch_id": batch.id, "counts": counts}
    merge_section(args.out, args.val_version, args.test_version, "SONNET_ONLY", section)
    print("SONNET_ONLY:", counts, "->", args.out)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    def versions(p: argparse.ArgumentParser) -> None:
        p.add_argument("--val-version", required=True)
        p.add_argument("--test-version", required=True)
        p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("similarity")
    p.add_argument("--dataset-dir", type=Path, required=True)
    p.add_argument("--cache", type=Path, default=REPO / "data" / "local" / "gemini-embed-cache.jsonl")
    p.add_argument("--model", default=EMBED_MODEL)
    p.add_argument("--dim", type=int, default=EMBED_DIM)
    versions(p)
    p.set_defaults(func=cmd_similarity)

    p = sub.add_parser("sonnet-prepare")
    p.add_argument("--dataset-dir", type=Path, required=True)
    p.add_argument("--batch-dir", type=Path, required=True)
    p.add_argument("--model", default=LLM_MODEL)
    p.set_defaults(func=cmd_sonnet_prepare)

    p = sub.add_parser("sonnet-submit")
    p.add_argument("--batch-dir", type=Path, required=True)
    p.set_defaults(func=cmd_sonnet_submit)

    p = sub.add_parser("sonnet-collect")
    p.add_argument("--batch-dir", type=Path, required=True)
    versions(p)
    p.set_defaults(func=cmd_sonnet_collect)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
