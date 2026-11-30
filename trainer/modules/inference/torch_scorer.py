"""(질문, 근거) 쌍 점수(로짓) 계산 — 평가(7.4.12) · 변환 지연 측정(7.4.15) · 판정 추론(7.4.26)이 같이 쓴다.

torch · transformers가 있는 학과 서버에서만 import한다.
- precision "fp16": 변환본(fp16)을 fp16 그대로 GPU에 올린다(서비스와 같은 조건). CPU에서는 쓰지 않는다.
- precision "fp32": 학습 체크포인트를 fp32로 올린다(fp16 하락 비교용).
- 입력은 학습과 같다: (질문, 근거), 최대 max_length, 넘치면 근거 뒤쪽을 자른다(only_second).
"""

from collections.abc import Sequence
from pathlib import Path

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

PRECISIONS = {"fp16": torch.float16, "fp32": torch.float32}


class TorchScorer:
    def __init__(self, model_dir: Path, precision: str = "fp16", max_length: int = 512, batch_size: int = 64):
        if precision not in PRECISIONS:
            raise ValueError(f"precision must be one of {sorted(PRECISIONS)}")
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        if precision == "fp16" and self.device.type != "cuda":
            raise RuntimeError("fp16 scoring needs CUDA")
        self.max_length = max_length
        self.batch_size = batch_size
        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir))
        self.model = AutoModelForSequenceClassification.from_pretrained(
            str(model_dir), torch_dtype=PRECISIONS[precision]).to(self.device).eval()

    @torch.no_grad()
    def score(self, items: Sequence[tuple[str, str]]) -> list[float]:
        """쌍마다 로짓(시그모이드 전). 결과를 CPU로 옮기므로 반환 시점에 GPU 계산이 끝나 있다."""
        out: list[float] = []
        for start in range(0, len(items), self.batch_size):
            chunk = items[start:start + self.batch_size]
            encoded = self.tokenizer([q for q, _ in chunk], [e for _, e in chunk], truncation="only_second",
                                     max_length=self.max_length, padding=True, return_tensors="pt").to(self.device)
            out.extend(self.model(**encoded).logits.view(-1).float().cpu().tolist())
        return out

    def close(self) -> None:
        del self.model
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


class TorchScorerFactory:
    def open(self, model_dir: Path, precision: str) -> TorchScorer:
        return TorchScorer(model_dir, precision)
