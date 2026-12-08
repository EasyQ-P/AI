"""변환 · 평가 시험용 가짜 백엔드. torch 없이 흐름(파일 · 지연 p95 · AUC · τ · 결과 옮기기)만 확인한다.

채점 규칙: 근거에 "[pos]"가 있으면 로짓 +2, 없으면 -2 → 시그모이드 약 0.881 / 0.119.
모델 폴더 이름이 "pretrained"면(베이스라인 ②) 모든 쌍에 0을 준다.
FLIP_FP16에 True를 주면 fp16 채점기가 답변 가능 질문 하나의 점수를 낮춰 fp16 하락을 만든다.
"""

from pathlib import Path


class FakeExportBackend:
    latencies = [float(v) for v in range(1, 101)]  # p95 = 95.0

    def convert(self, checkpoint_dir: Path, output_dir: Path) -> None:
        source = (checkpoint_dir / "model.safetensors").read_bytes()
        (output_dir / "model.safetensors").write_bytes(b"fp16:" + source)
        (output_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    def latencies_ms(self, model_dir: Path, n_pairs: int, repeats: int) -> list:
        assert (model_dir / "model.safetensors").is_file()
        return list(self.latencies)


class FakeScorer:
    def __init__(self, precision: str, flip: bool, pretrained: bool = False):
        self.precision = precision
        self.flip = flip
        self.pretrained = pretrained
        self.closed = False

    def score(self, items) -> list:
        if self.pretrained:  # 파인튜닝 전 모델: 모두 같은 점수(AUC 0.5)
            return [0.0] * len(items)
        out = []
        for question, evidence in items:
            logit = 2.0 if "[pos]" in evidence else -2.0
            if self.flip and self.precision == "fp16" and question == "vq 1" and logit > 0:
                logit = -3.0  # 답변 가능 질문 1번을 이관 대상보다 낮게
            out.append(logit)
        return out

    def close(self) -> None:
        self.closed = True


class FakeScorerFactory:
    def __init__(self, flip: bool = False):
        self.flip = flip
        self.opened: list = []

    def open(self, model_dir: Path, precision: str) -> FakeScorer:
        assert Path(model_dir).is_dir()
        scorer = FakeScorer(precision, self.flip, pretrained=Path(model_dir).name == "pretrained")
        self.opened.append((Path(model_dir).name, precision, scorer))
        return scorer


def FlipScorerFactory() -> FakeScorerFactory:  # noqa: N802  (작업 입력에 "모듈:이름"으로 넘긴다)
    return FakeScorerFactory(flip=True)


def run_export_with_fake(ctx):
    from modules.export.job import run_export_job

    ctx.payload["backend"] = "tests.eval_fakes:FakeExportBackend"
    ctx.payload["repeats"] = 3
    return run_export_job(ctx)


def run_eval_with_fake(ctx):
    from modules.evaluate.job import run_eval_job

    ctx.payload["factory"] = "tests.eval_fakes:FakeScorerFactory"
    return run_eval_job(ctx)
