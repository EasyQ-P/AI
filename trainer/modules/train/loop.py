"""학습 흐름(T-05 · T-06, ch04 4.3): 시드마다 에폭 반복 → 검증셋 질문 단위 ROC-AUC → 조기 종료 → 최고 체크포인트.

torch에 기대는 부분(모델 적재 · 한 에폭 학습 · 점수 · 저장)은 백엔드(torch_backend.TorchBackend)가 맡는다.
이 파일은 torch 없이 돌아서 가짜 백엔드로 시험할 수 있다.

- 조기 종료: 검증 AUC가 patience 에폭 연속 오르지 않으면 그 시드를 멈춘다(patience 0이면 끝까지 돈다).
- 시드: seeds 각각 학습해 검증 AUC가 가장 높은 시드의 최고 에폭 체크포인트를 남기고, 평균 · 표준편차를 기록한다.
- 저장: {output_dir}/seed-{seed}/ 에 시드별 최고 에폭을 fp32로 저장하고, 끝나면 최고 시드를 {output_dir}/checkpoint/로
  옮긴 뒤 나머지는 지운다(체크포인트 하나가 약 2.3 GB).
- valid_loss: 질문 단위 BCE(질문 점수 = 후보 로짓 최고값, 타깃 = 답변 가능 1 / 이관 대상 0). 설계에 정의가 없어 AUC와
  같은 질문 단위로 맞췄다.
"""

import json
import math
import shutil
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from modules.train.metrics import question_level
from modules.train.pairs import EvalQuestion, Pair, build_eval_questions, build_pairs, read_jsonl

TRAIN_FILE = "train.jsonl"
VALIDATION_FILE = "validation.jsonl"
CHECKPOINT_DIR = "checkpoint"
META_FILE = "train_meta.json"
PROGRESS_CAP = 0.99  # 다 끝나기 전에는 1.0을 보내지 않는다(1.0은 작업 실행기가 SUCCEEDED 때 채운다)


class SeedRun(Protocol):
    def train_epoch(self, pairs: Sequence[Pair], on_step: Callable[[], None]) -> float: ...

    def score(self, items: Sequence[tuple[str, str]]) -> list[float]: ...

    def save(self, path: Path) -> None: ...

    def close(self) -> None: ...


class Backend(Protocol):
    def batches_per_epoch(self, n_pairs: int, config: dict) -> int: ...

    def start(self, config: dict, seed: int, init_from: Optional[str], pos_weight: float, n_pairs: int) -> SeedRun: ...


@dataclass
class SeedResult:
    seed: int
    best_epoch: int
    valid_auc: float
    curve: list[dict]


@dataclass
class CheckpointInfo:
    """7.4.29 train의 반환값: 경로 · best_epoch · curve · seed와 시드 요약."""

    path: Path
    best_epoch: int
    curve: list[dict]
    seed: int
    valid_auc: float
    config: dict
    seeds: list[SeedResult] = field(default_factory=list)
    counts: dict = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        aucs = [s.valid_auc for s in self.seeds]
        return {
            "seed": self.seed,
            "best_epoch": self.best_epoch,
            "valid_auc": self.valid_auc,
            "valid_auc_mean": statistics.mean(aucs) if aucs else None,
            "valid_auc_std": statistics.stdev(aucs) if len(aucs) > 1 else 0.0,
            "seeds": [asdict(s) for s in self.seeds],
            "pairs": self.counts,
        }


def _flatten(questions: Sequence[EvalQuestion]) -> list[tuple[str, str]]:
    return [(q.question, evidence) for q in questions for evidence in q.evidences]


def _split(logits: Sequence[float], questions: Sequence[EvalQuestion]) -> list[list[float]]:
    out, start = [], 0
    for q in questions:
        out.append(list(logits[start:start + len(q.evidences)]))
        start += len(q.evidences)
    return out


def _default_backend() -> Backend:
    from modules.train.torch_backend import TorchBackend  # torch는 학습 때만 import

    return TorchBackend()


def train(
    config: dict,
    dataset_version: str,
    init_from: Optional[str] = None,
    *,
    dataset_dir: Path,
    output_dir: Path,
    backend: Optional[Backend] = None,
    report: Optional[Callable[..., None]] = None,
    check_cancel: Optional[Callable[[], None]] = None,
) -> CheckpointInfo:
    """bge-reranker-v2-m3 파인튜닝(fp16 혼합 정밀도) → CheckpointInfo (7.4.29 train)."""
    report = report or (lambda **_: None)
    check_cancel = check_cancel or (lambda: None)
    backend = backend or _default_backend()

    pair_set = build_pairs(read_jsonl(dataset_dir / TRAIN_FILE), config["hard_negatives"])
    pos_weight = pair_set.pos_weight if config["pos_weight"] == "auto" else float(config["pos_weight"])
    questions = build_eval_questions(read_jsonl(dataset_dir / VALIDATION_FILE))
    targets = [q.target for q in questions]
    if len(set(targets)) < 2:
        raise ValueError("validation set needs both answerable and escalation questions")
    items = _flatten(questions)

    seeds = list(config["seeds"])
    epochs = int(config["epochs"])
    patience = int(config["patience"])
    effective = dict(config, pos_weight=round(pos_weight, 4))
    per_epoch = max(backend.batches_per_epoch(len(pair_set.pairs), config), 1)
    total_steps = len(seeds) * epochs * per_epoch
    report_every = max(total_steps // 100, 1)
    done = 0

    def progress() -> float:
        return min(done / total_steps, PROGRESS_CAP)

    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[SeedResult] = []
    for seed_index, seed in enumerate(seeds):
        check_cancel()
        curve: list[dict] = []
        best_auc, best_epoch, bad = -math.inf, 0, 0
        report(progress=progress(), curve=curve, config=dict(effective, seed=seed))
        run = backend.start(config, seed, init_from, pos_weight, len(pair_set.pairs))
        try:
            for epoch in range(1, epochs + 1):

                def on_step() -> None:
                    nonlocal done
                    done += 1
                    if done % report_every == 0:
                        report(progress=progress())
                    check_cancel()

                train_loss = run.train_epoch(pair_set.pairs, on_step)
                logits = run.score(items)
                metrics = question_level(_split(logits, questions), targets)
                auc = metrics["valid_auc"]
                curve.append({
                    "seed": seed,
                    "epoch": epoch,
                    "train_loss": round(train_loss, 6),
                    "valid_loss": round(metrics["valid_loss"], 6),
                    "valid_auc": round(auc, 6),
                })
                if auc > best_auc:
                    best_auc, best_epoch, bad = auc, epoch, 0
                    run.save(output_dir / f"seed-{seed}")
                else:
                    bad += 1
                report(progress=progress(), curve=curve, best_epoch=best_epoch)
                if patience > 0 and bad >= patience:
                    break
                check_cancel()
        finally:
            run.close()
        results.append(SeedResult(seed=seed, best_epoch=best_epoch, valid_auc=best_auc, curve=curve))
        done = (seed_index + 1) * epochs * per_epoch  # 조기 종료로 건너뛴 몫을 채운다
        report(progress=progress())

    best = max(results, key=lambda r: r.valid_auc)
    final_dir = output_dir / CHECKPOINT_DIR
    if final_dir.exists():
        shutil.rmtree(final_dir)
    (output_dir / f"seed-{best.seed}").rename(final_dir)
    for result in results:
        leftover = output_dir / f"seed-{result.seed}"
        if leftover.exists():
            shutil.rmtree(leftover)

    effective["seed"] = best.seed
    info = CheckpointInfo(path=final_dir, best_epoch=best.best_epoch, curve=best.curve, seed=best.seed,
                          valid_auc=best.valid_auc, config=effective, seeds=results, counts=pair_set.counts)
    meta = {"dataset_version": dataset_version, "init_from": init_from, "config": effective, **info.summary()}
    (final_dir / META_FILE).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return info
