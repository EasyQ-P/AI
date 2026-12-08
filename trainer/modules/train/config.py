"""학습 파라미터 기본값과 허용 범위 (7.4.10 · 7.4.11, ch04 4.3)."""

from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "base_model": "BAAI/bge-reranker-v2-m3",
    "max_length": 512,
    "learning_rate": 2e-5,
    "hard_negatives": 2,
    "pos_weight": "auto",
    "batch_size": 16,
    "grad_accum": 2,
    "epochs": 3,
    "patience": 1,
    "weight_decay": 0.01,
    "warmup_ratio": 0.1,
    "mixed_precision": True,
    "seeds": [42, 43, 44],
}
CONFIG_KEYS = tuple(DEFAULT_CONFIG)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _in_range(value: Any, low: float, high: float) -> bool:
    return _is_number(value) and low <= value <= high


# 키마다 허용 조건. 설계에 범위가 적힌 키(learning_rate · epochs · hard_negatives · batch_size)는 7.4.11 그대로,
# 나머지는 값이 뜻을 갖는 최소 조건만 본다.
_RULES = {
    "base_model": (lambda v: isinstance(v, str) and v.strip() != "", "non-empty string"),
    "max_length": (lambda v: _is_int(v) and 16 <= v <= 8192, "integer 16~8192"),
    "learning_rate": (lambda v: _in_range(v, 1e-6, 1e-4), "1e-6~1e-4"),
    "hard_negatives": (lambda v: _is_int(v) and 1 <= v <= 3, "integer 1~3"),
    "pos_weight": (lambda v: v == "auto" or (_is_number(v) and v > 0), "\"auto\" or number > 0"),
    "batch_size": (lambda v: _is_int(v) and v in (8, 16), "8 or 16"),
    "grad_accum": (lambda v: _is_int(v) and 1 <= v <= 64, "integer 1~64"),
    "epochs": (lambda v: _is_int(v) and 1 <= v <= 10, "integer 1~10"),
    "patience": (lambda v: _is_int(v) and 0 <= v <= 10, "integer 0~10"),
    "weight_decay": (lambda v: _in_range(v, 0, 1), "0~1"),
    "warmup_ratio": (lambda v: _in_range(v, 0, 1), "0~1"),
    "mixed_precision": (lambda v: isinstance(v, bool), "true or false"),
    "seeds": (
        lambda v: isinstance(v, list) and 1 <= len(v) <= 10 and all(_is_int(s) for s in v) and len(set(v)) == len(v),
        "1~10 distinct integers",
    ),
}


def config_errors(config: dict) -> list[str]:
    """범위를 벗어난 키와 허용 범위("key: rule"). 비어 있으면 통과. 모르는 키도 오류로 본다."""
    errors = [f"{key}: unknown key" for key in config if key not in _RULES]
    for key, value in config.items():
        rule = _RULES.get(key)
        if rule is not None and not rule[0](value):
            errors.append(f"{key}: {rule[1]}")
    return errors


def merge_config(base: dict, override: dict) -> dict:
    """기본값에 이번에만 바꿀 값을 덮어쓴다. 기본값에 빠진 키는 DEFAULT_CONFIG로 채운다."""
    merged = dict(DEFAULT_CONFIG)
    merged.update(base)
    merged.update(override)
    return merged
