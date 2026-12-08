"""학습모듈 (L2) — T-05~T-08. 담당: 최의찬.

- build_pairs(dataset, hard_negatives): (질문, 근거, 0/1) 쌍과 pos_weight (pairs.py)
- train(config, dataset_version, init_from): 파인튜닝 → CheckpointInfo (loop.py, torch 부분은 torch_backend.py)
- 기본 학습 파라미터와 허용 범위 (config.py), 작업 핸들러 (job.py)
torch는 train을 실제로 돌릴 때만 import한다(API 프로세스 · CI에는 torch가 없다).
"""

from modules.train.config import CONFIG_KEYS, DEFAULT_CONFIG, config_errors, merge_config
from modules.train.loop import CheckpointInfo, train
from modules.train.pairs import Pair, PairSet, build_eval_questions, build_pairs

__all__ = [
    "CONFIG_KEYS",
    "DEFAULT_CONFIG",
    "CheckpointInfo",
    "Pair",
    "PairSet",
    "build_eval_questions",
    "build_pairs",
    "config_errors",
    "merge_config",
    "train",
]
