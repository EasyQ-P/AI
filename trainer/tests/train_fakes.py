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
        if self.backend.write_weights:  # 변환 입력(자동 연결 학습 시험)
            (path / "model.safetensors").write_bytes(b"fp32-weights")

    def close(self) -> None:
        self.closed = True
        self.backend.closed.append(self.seed)


class FakeBackend:
    write_weights = False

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


class FakeBackendWithWeights(FakeBackend):
    write_weights = True


def _run_pipeline(ctx, factory: str, backend: str = "tests.train_fakes:FakeBackendWithWeights"):
    from modules.train.job import run_train_job

    ctx.payload["backend"] = backend
    spec = ctx.payload.get("pipeline")
    if spec:
        spec["export"].update(backend="tests.eval_fakes:FakeExportBackend", repeats=3)
        spec["eval"]["factory"] = factory
    return run_train_job(ctx)


def run_pipeline_with_fake(ctx):
    """자동 연결 학습 시험용: 학습 · 변환 · 평가 모두 가짜 백엔드."""
    return _run_pipeline(ctx, "tests.eval_fakes:FakeScorerFactory")


def run_pipeline_with_flip(ctx):
    """fp16 채점기가 검증 질문 하나를 낮춰 fp16 하락이 생긴다 → HELD(precision_drop)."""
    return _run_pipeline(ctx, "tests.eval_fakes:FlipScorerFactory")


def run_pipeline_export_fails(ctx):
    """체크포인트에 model.safetensors가 없다 → 변환 단계에서 FAILED."""
    return _run_pipeline(ctx, "tests.eval_fakes:FakeScorerFactory", backend="tests.train_fakes:FakeBackend")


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


def make_test_row(qid: str, label: str, source: str, pos_at: Optional[int] = None,
             gold_at: Optional[int] = None, gold_in: bool = True) -> dict:
    """시험셋 행. pos_at 후보에 "[pos]"(가짜 채점기 높은 점수), gold_at 후보가 정답 근거."""
    candidates = [{"evidence_id": f"{qid}-c{k}", "evidence_text": f"c {qid}-{k}"} for k in range(3)]
    if pos_at is not None:
        candidates[pos_at]["evidence_text"] = f"[pos] c {qid}-{pos_at}"
    answerable = label == "ANSWERABLE"
    gold = [f"{qid}-c{gold_at}"] if gold_at is not None else ([f"{qid}-elsewhere"] if answerable else [])
    return {"eval_question_id": qid, "question_text": f"tq {qid}", "label": label, "question_source": source,
            "candidates": candidates, "gold_evidence_ids": gold, "gold_in_candidates": answerable and gold_in}


# 질문 평가 대상: t1 · t2(답변 가능) · t5 · t6 · t7(이관 대상). t3 · t4는 검색이 정답 근거를 놓친 답변 가능 질문
TEST_ROWS = [
    make_test_row("t1", "ANSWERABLE", "HUMAN", pos_at=1, gold_at=1),
    make_test_row("t2", "ANSWERABLE", "STUDENT", pos_at=1, gold_at=2),  # 답하지만 1순위가 정답 근거가 아니다
    make_test_row("t3", "ANSWERABLE", "HUMAN", pos_at=0, gold_in=False),  # 정답 근거 없이 답한다
    make_test_row("t4", "ANSWERABLE", "HUMAN", gold_in=False),
    make_test_row("t5", "INSUFFICIENT_EVIDENCE", "HUMAN"),
    make_test_row("t6", "OPINION", "STUDENT", pos_at=0),  # 오답 즉답
    make_test_row("t7", "INSUFFICIENT_EVIDENCE", "STUDENT"),
]


def write_dataset(directory: Path, with_test: bool = False) -> Path:
    """양성 3 · 음성 2 · 어려운 오답 3(한 질문에 hn1~hn3), 검증 질문 5(정답 누락 1 포함). with_test면 시험셋 7."""
    directory.mkdir(parents=True, exist_ok=True)
    if with_test:
        (directory / "test.jsonl").write_text("".join(json.dumps(r) + "\n" for r in TEST_ROWS), encoding="utf-8")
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
