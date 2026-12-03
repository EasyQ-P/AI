"""학과 서버 패키지(torch 2.1.2 + transformers 4.57.2 + tokenizers 0.22.1)에서 transformers를 쓰기 위한 호환 처리.

학과 서버에는 패키지를 직접 설치하지 않으므로(관리자 설치만) 서버에 깔린 버전에 맞춘다. 2026-12-03 서버에서
bge-reranker-v2-m3로 불러오기 · 학습 1스텝 · fp16 변환 · 지연 측정까지 확인했다.

1. torch 2.1에는 register_pytree_node가 _register_pytree_node 이름으로만 있다. transformers 4.57은 torch 2.2의
   이름을 써서 import에서 멈추므로, 없을 때만 이름을 이어 준다. torch 2.2 이상에서는 아무것도 하지 않는다.
2. transformers 4.57.2는 어휘가 10만 개를 넘는 토크나이저를 로컬 폴더에서 불러올 때
   `'dict' object has no attribute 'model_type'` 오류를 낸다(버그). 이때만 tokenizer.json에서 직접 만든다.

transformers는 이 모듈을 거쳐 가져온다(1번이 transformers보다 먼저 실행돼야 한다).
"""

import json
from pathlib import Path
from typing import Any, Optional, Union

import torch.utils._pytree as _pytree


def patch_pytree(module: Any) -> bool:
    """module에 register_pytree_node가 없고 _register_pytree_node만 있으면 이어 준다. 이었으면 True."""
    if hasattr(module, "register_pytree_node") or not hasattr(module, "_register_pytree_node"):
        return False
    legacy = module._register_pytree_node

    def register_pytree_node(typ, flatten_fn, unflatten_fn, *, serialized_type_name=None,
                             to_dumpable_context=None, from_dumpable_context=None, flatten_with_keys_fn=None):
        # serialized_type_name · flatten_with_keys_fn은 torch.export 직렬화용이라 우리 경로에서는 쓰지 않는다
        legacy(typ, flatten_fn, unflatten_fn, to_dumpable_context=to_dumpable_context,
               from_dumpable_context=from_dumpable_context)

    module.register_pytree_node = register_pytree_node
    return True


patch_pytree(_pytree)

from transformers import (  # noqa: E402
    AutoModelForSequenceClassification,
    AutoTokenizer,
    PreTrainedTokenizerFast,
    get_linear_schedule_with_warmup,
)

__all__ = ["AutoModelForSequenceClassification", "get_linear_schedule_with_warmup", "load_tokenizer"]

SPECIAL_TOKENS = ("bos_token", "eos_token", "unk_token", "sep_token", "pad_token", "cls_token", "mask_token")
BUG_MESSAGE = "'dict' object has no attribute 'model_type'"
# XLM-RoBERTa(bge-reranker-v2-m3) 입력. token_type_ids를 쓰지 않는다.
DEFAULT_INPUT_NAMES = ["input_ids", "attention_mask"]


def load_tokenizer(source: Union[str, Path]):
    """AutoTokenizer로 불러오고, transformers 4.57.2 버그일 때만 tokenizer.json에서 직접 만든다."""
    try:
        return AutoTokenizer.from_pretrained(str(source))
    except AttributeError as error:
        directory = Path(source)
        if BUG_MESSAGE not in str(error) or not (directory / "tokenizer.json").is_file():
            raise
        return tokenizer_from_files(directory)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _token_text(value: Any) -> Optional[str]:
    if isinstance(value, dict):  # {"content": "<s>", ...} 형식
        value = value.get("content")
    return value if isinstance(value, str) else None


def tokenizer_from_files(directory: Path) -> PreTrainedTokenizerFast:
    """tokenizer.json + 폴더의 설정 파일(특수 토큰 · 최대 길이)로 빠른 토크나이저를 만든다."""
    config = _read_json(directory / "tokenizer_config.json")
    config.update(_read_json(directory / "special_tokens_map.json"))
    kwargs: dict = {}
    for key in SPECIAL_TOKENS:
        text = _token_text(config.get(key))
        if text is not None:
            kwargs[key] = text
    if isinstance(config.get("model_max_length"), int):
        kwargs["model_max_length"] = config["model_max_length"]
    names = config.get("model_input_names")
    kwargs["model_input_names"] = list(names) if isinstance(names, list) else DEFAULT_INPUT_NAMES
    return PreTrainedTokenizerFast(tokenizer_file=str(directory / "tokenizer.json"), **kwargs)
