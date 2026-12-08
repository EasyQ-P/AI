"""학과 서버 호환 처리(modules.hf_compat). torch · transformers가 있을 때만 돈다(CI는 건너뜀)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("torch")
hf_compat = pytest.importorskip("modules.hf_compat")  # transformers보다 먼저 호환 처리

WORDS = ["question", "evidence", "lecture", "slide", "answer", "what", "is", "the", "a", "of"]


def build_tokenizer(directory: Path) -> Path:
    """XLM-R과 같은 특수 토큰 번호 · 쌍 입력 형식의 작은 토크나이저를 저장한다."""
    from tokenizers import Tokenizer, models, pre_tokenizers, processors

    specials = ["<s>", "<pad>", "</s>", "<unk>", "<mask>"]
    vocab = {token: i for i, token in enumerate(specials + WORDS)}
    core = Tokenizer(models.WordLevel(vocab, unk_token="<unk>"))
    core.pre_tokenizer = pre_tokenizers.Whitespace()
    core.post_processor = processors.TemplateProcessing(
        single="<s> $A </s>", pair="<s> $A </s> </s> $B </s>",
        special_tokens=[("<s>", vocab["<s>"]), ("</s>", vocab["</s>"])])
    tokenizer = hf_compat.PreTrainedTokenizerFast(
        tokenizer_object=core, bos_token="<s>", eos_token="</s>", unk_token="<unk>", pad_token="<pad>",
        cls_token="<s>", sep_token="</s>", mask_token="<mask>", model_max_length=512,
        model_input_names=["input_ids", "attention_mask"])
    tokenizer.save_pretrained(str(directory))
    return directory


def encode(tokenizer):
    return tokenizer(["what is the lecture", "what is a slide"], ["the answer of the lecture is evidence", "a"],
                     truncation="only_second", max_length=10, padding=True)


def test_patch_pytree_adds_name_only_when_missing():
    calls = []
    old = SimpleNamespace(_register_pytree_node=lambda *args, **kwargs: calls.append((args, kwargs)))
    assert hf_compat.patch_pytree(old) is True
    old.register_pytree_node(dict, "flatten", "unflatten", serialized_type_name="x.Y")
    assert calls == [((dict, "flatten", "unflatten"), {"to_dumpable_context": None, "from_dumpable_context": None})]

    def current(*args, **kwargs):
        return None

    new = SimpleNamespace(register_pytree_node=current, _register_pytree_node=lambda *args: None)
    assert hf_compat.patch_pytree(new) is False
    assert new.register_pytree_node is current
    assert hf_compat.patch_pytree(SimpleNamespace()) is False


def test_fallback_tokenizer_matches_auto_tokenizer(tmp_path, monkeypatch):
    directory = build_tokenizer(tmp_path / "tok")
    expected = encode(hf_compat.load_tokenizer(directory))

    def buggy(*args, **kwargs):
        raise AttributeError(hf_compat.BUG_MESSAGE)

    monkeypatch.setattr(hf_compat.AutoTokenizer, "from_pretrained", buggy)
    fallback = hf_compat.load_tokenizer(directory)
    assert isinstance(fallback, hf_compat.PreTrainedTokenizerFast)
    assert fallback.pad_token == "<pad>" and fallback.model_max_length == 512
    assert encode(fallback) == expected
    assert "token_type_ids" not in encode(fallback)


def test_fallback_tokenizer_survives_save_and_reload(tmp_path, monkeypatch):
    """변환 · 체크포인트 저장처럼 우회 토크나이저를 저장했다가 다시 불러도 같은 입력이 나와야 한다."""
    directory = build_tokenizer(tmp_path / "tok")
    expected = encode(hf_compat.load_tokenizer(directory))

    def buggy(*args, **kwargs):
        raise AttributeError(hf_compat.BUG_MESSAGE)

    with monkeypatch.context() as patch:
        patch.setattr(hf_compat.AutoTokenizer, "from_pretrained", buggy)
        hf_compat.load_tokenizer(directory).save_pretrained(str(tmp_path / "saved"))
        assert encode(hf_compat.load_tokenizer(tmp_path / "saved")) == expected  # 버그 경로로 다시 읽기
    assert encode(hf_compat.load_tokenizer(tmp_path / "saved")) == expected  # 정상 경로로 다시 읽기


def test_other_attribute_errors_are_not_hidden(tmp_path, monkeypatch):
    directory = build_tokenizer(tmp_path / "tok")

    def broken(*args, **kwargs):
        raise AttributeError("something else")

    monkeypatch.setattr(hf_compat.AutoTokenizer, "from_pretrained", broken)
    with pytest.raises(AttributeError, match="something else"):
        hf_compat.load_tokenizer(directory)
