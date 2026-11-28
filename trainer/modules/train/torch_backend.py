"""torch · transformers 학습 백엔드 (ch04 4.3). 학과 서버(GPU)에서만 import한다.

- 모델: AutoModelForSequenceClassification(출력 1개, bge-reranker-v2-m3) · 입력 (질문, 근거) 쌍
- 길이: 최대 max_length, 배치마다 가장 긴 쌍에 맞춰 채움(dynamic padding), 넘치면 근거 뒤쪽을 자른다
- 손실: BCEWithLogits(pos_weight) · 최적화: AdamW(weight decay, bias · LayerNorm 제외) + 선형 감소(warmup 비율)
- 정밀도: CUDA에서 mixed_precision이면 fp16 autocast + GradScaler. 가중치는 fp32로 두고 저장한다
- 실효 배치 = batch_size × grad_accum
"""

import math
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Callable, Optional

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup

from modules.train.pairs import Pair

SCORE_BATCH = 64
NO_DECAY = ("bias", "LayerNorm.weight", "layer_norm.weight")


class TorchSeedRun:
    def __init__(self, config: dict, seed: int, init_from: Optional[str], pos_weight: float, n_pairs: int):
        random.seed(seed)
        torch.manual_seed(seed)
        torch.cuda.manual_seed_all(seed)
        self.rng = random.Random(seed)
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.batch_size = int(config["batch_size"])
        self.grad_accum = int(config["grad_accum"])
        self.max_length = int(config["max_length"])
        self.use_amp = bool(config["mixed_precision"]) and self.device.type == "cuda"

        source = init_from or config["base_model"]
        self.tokenizer = AutoTokenizer.from_pretrained(source)
        self.model = AutoModelForSequenceClassification.from_pretrained(source, num_labels=1).to(self.device)

        groups = [
            {"params": [p for n, p in self.model.named_parameters() if not any(k in n for k in NO_DECAY)],
             "weight_decay": float(config["weight_decay"])},
            {"params": [p for n, p in self.model.named_parameters() if any(k in n for k in NO_DECAY)],
             "weight_decay": 0.0},
        ]
        self.optimizer = torch.optim.AdamW(groups, lr=float(config["learning_rate"]))
        steps_per_epoch = math.ceil(math.ceil(n_pairs / self.batch_size) / self.grad_accum)
        total = steps_per_epoch * int(config["epochs"])
        self.scheduler = get_linear_schedule_with_warmup(
            self.optimizer, int(total * float(config["warmup_ratio"])), total)
        self.scaler = torch.cuda.amp.GradScaler(enabled=self.use_amp)
        self.loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=torch.tensor([pos_weight], device=self.device))

    def _encode(self, questions: Sequence[str], evidences: Sequence[str]):
        return self.tokenizer(list(questions), list(evidences), truncation="only_second",
                              max_length=self.max_length, padding=True, return_tensors="pt").to(self.device)

    def train_epoch(self, pairs: Sequence[Pair], on_step: Callable[[], None]) -> float:
        self.model.train()
        order = list(range(len(pairs)))
        self.rng.shuffle(order)
        batches = [order[i:i + self.batch_size] for i in range(0, len(order), self.batch_size)]
        self.optimizer.zero_grad(set_to_none=True)
        total = 0.0
        for index, batch in enumerate(batches):
            encoded = self._encode([pairs[i].question for i in batch], [pairs[i].evidence for i in batch])
            labels = torch.tensor([float(pairs[i].target) for i in batch], device=self.device)
            with torch.autocast(device_type=self.device.type, dtype=torch.float16, enabled=self.use_amp):
                logits = self.model(**encoded).logits.view(-1)
            loss = self.loss_fn(logits.float(), labels)
            self.scaler.scale(loss / self.grad_accum).backward()
            total += loss.item()
            if (index + 1) % self.grad_accum == 0 or index + 1 == len(batches):
                self.scaler.step(self.optimizer)
                self.scaler.update()
                self.scheduler.step()
                self.optimizer.zero_grad(set_to_none=True)
            on_step()
        return total / max(len(batches), 1)

    @torch.no_grad()
    def score(self, items: Sequence[tuple[str, str]]) -> list[float]:
        self.model.eval()
        out: list[float] = []
        for start in range(0, len(items), SCORE_BATCH):
            chunk = items[start:start + SCORE_BATCH]
            encoded = self._encode([q for q, _ in chunk], [e for _, e in chunk])
            with torch.autocast(device_type=self.device.type, dtype=torch.float16, enabled=self.use_amp):
                logits = self.model(**encoded).logits.view(-1)
            out.extend(logits.float().cpu().tolist())
        return out

    def save(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        self.model.save_pretrained(str(path), safe_serialization=True)
        self.tokenizer.save_pretrained(str(path))

    def close(self) -> None:
        del self.model, self.optimizer, self.scheduler
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


class TorchBackend:
    def batches_per_epoch(self, n_pairs: int, config: dict) -> int:
        return math.ceil(n_pairs / int(config["batch_size"]))

    def start(self, config: dict, seed: int, init_from: Optional[str], pos_weight: float, n_pairs: int) -> TorchSeedRun:
        return TorchSeedRun(config, seed, init_from, pos_weight, n_pairs)
