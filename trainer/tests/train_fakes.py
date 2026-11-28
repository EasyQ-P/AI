"""학습 시험용 가짜 백엔드 · 데이터. torch 없이 학습 흐름(에폭 · 조기 종료 · 시드 선택 · 저장)만 확인한다.

점수 규칙: 근거에 "[pos]"가 있으면 그 에폭의 품질 q, 없으면 0.
q > 0이면 답변 가능 질문 최고 점수가 이관 대상보다 높아 AUC 1.0, q = 0이면 전부 동점이라 AUC 0.5.
"""

import json
from pathlib import Path
from typing import Optional

# 시드 → 에폭별 품질. 없는 시드는 DEFAULT_SCHEDULE
DEFAULT_SCHEDULE = [0.0, 1.0, 0.0, 1.0]


class FakeSeedRun:
    def __init__(self, backend: "FakeBackend", seed: int, pos_weight: float):
        self.backend = backend
        self.seed = seed
        self.pos_weight = pos_weight
        self.epoch = 0
        self.closed = False

    def train_epoch(self, pairs, on_step) -> float:
        self.epoch += 1
        for _ in range(self.backend.batches):
            on_step()
        return 1.0 / self.epoch

    def _quality(self) -> float:
        schedule = self.backend.schedule.get(self.seed, DEFAULT_SCHEDULE)
        return schedule[min(self.epoch, len(schedule)) - 1]

    def score(self, items) -> list:
        q = self._quality()
        return [q if "[pos]" in evidence else 0.0 for _, evidence in items]

    def save(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        (path / "weights.json").write_text(json.dumps({"seed": self.seed, "epoch": self.epoch}), encoding="utf-8")

    def close(self) -> None:
        self.closed = True
        self.backend.closed.append(self.seed)


class FakeBackend:
    def __init__(self, schedule: Optional[dict] = None, batches: int = 2):
        self.schedule = schedule or {}
        self.batches = batches
        self.runs: list = []
        self.closed: list = []

    def batches_per_epoch(self, n_pairs: int, config: dict) -> int:
        return self.batches

    def start(self, config, seed, init_from, pos_weight, n_pairs):
        run = FakeSeedRun(self, seed, pos_weight)
        self.runs.append(run)
        return run


def run_with_fake(ctx):
    """작업 실행기 시험용: 가짜 백엔드로 실제 학습 핸들러를 돌린다."""
    from modules.train.job import run_train_job

    ctx.payload["backend"] = "tests.train_fakes:FakeBackend"
    return run_train_job(ctx)


def train_row(pair_id: str, target: int, hard_negative: bool = False) -> dict:
    return {
        "pair_id": pair_id,
        "question_text": f"q {pair_id.split(':')[0]}",
        "evidence_text": f"e {pair_id}",
        "label": "ANSWERABLE" if target else "INSUFFICIENT_EVIDENCE",
        "target": target,
        "is_hard_negative": hard_negative,
    }


def eval_row(index: int, label: str, gold_in_candidates: bool = True) -> dict:
    answerable = label == "ANSWERABLE"
    candidates = [{"evidence_text": f"c{index}-{k}"} for k in range(3)]
    if answerable and gold_in_candidates:
        candidates[1]["evidence_text"] = f"[pos] c{index}-1"
    return {
        "question_text": f"vq {index}",
        "label": label,
        "candidates": candidates,
        "gold_in_candidates": answerable and gold_in_candidates,
    }


def write_dataset(directory: Path) -> Path:
    """양성 3 · 음성 2 · 어려운 오답 3(한 질문에 hn1~hn3), 검증 질문 5(정답 누락 1 포함)."""
    directory.mkdir(parents=True, exist_ok=True)
    train = [
        train_row("a1", 1), train_row("a1:hn1", 0, True), train_row("a1:hn2", 0, True), train_row("a1:hn3", 0, True),
        train_row("a2", 1), train_row("a3", 1), train_row("n1", 0), train_row("n2", 0),
    ]
    validation = [
        eval_row(1, "ANSWERABLE"), eval_row(2, "ANSWERABLE"), eval_row(3, "ANSWERABLE", gold_in_candidates=False),
        eval_row(4, "INSUFFICIENT_EVIDENCE"), eval_row(5, "OPINION"),
    ]
    for name, rows in (("train.jsonl", train), ("validation.jsonl", validation)):
        (directory / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return directory
