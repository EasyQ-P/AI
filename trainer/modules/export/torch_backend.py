"""fp16 변환 · 지연 측정의 torch 부분 (학과 서버 GPU에서만 import)."""

import time
from pathlib import Path

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from modules.inference.torch_scorer import TorchScorer

WARMUP = 5
# 가짜 입력: 질문 약 20단어, 근거는 최대 길이(512토큰)를 채울 만큼 → 가장 느린 경우를 잰다
DUMMY_QUESTION = " ".join(["question"] * 20)
DUMMY_EVIDENCE = " ".join(["evidence"] * 600)


class TorchExportBackend:
    def convert(self, checkpoint_dir: Path, output_dir: Path) -> None:
        model = AutoModelForSequenceClassification.from_pretrained(str(checkpoint_dir), torch_dtype=torch.float32)
        model = model.half()
        model.save_pretrained(str(output_dir), safe_serialization=True)
        AutoTokenizer.from_pretrained(str(checkpoint_dir)).save_pretrained(str(output_dir))
        del model

    def latencies_ms(self, model_dir: Path, n_pairs: int, repeats: int) -> list[float]:
        if not torch.cuda.is_available():
            raise RuntimeError("latency must be measured on the GPU (CUDA not available)")
        scorer = TorchScorer(model_dir, "fp16", batch_size=n_pairs)
        items = [(DUMMY_QUESTION, DUMMY_EVIDENCE)] * n_pairs
        try:
            for _ in range(WARMUP):
                scorer.score(items)
            out = []
            for _ in range(repeats):
                start = time.perf_counter()
                scorer.score(items)  # 결과를 CPU로 옮기며 GPU 계산이 끝날 때까지 기다린다
                out.append((time.perf_counter() - start) * 1000)
            return out
        finally:
            scorer.close()
