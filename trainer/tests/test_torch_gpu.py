"""실제 torch 코드 확인(학습 · fp16 변환 · 지연 측정 · 채점 · 평가). CUDA가 있을 때만 돈다(CI · torch 없는 PC는 건너뜀).

모델은 내려받지 않고 아주 작은 XLM-RoBERTa(무작위 가중치, 단어 단위 토크나이저)를 그 자리에서 만든다.
bge-reranker-v2-m3와 같은 클래스 · 입력 형식(<s> 질문 </s></s> 근거 </s>, token_type_ids 없음)이라
코드 경로(토큰화 · 자르기 · autocast · GradScaler · 저장 · .half() · 다시 읽기)를 그대로 지난다.
숫자(AUC · 지연)는 의미 없고, 끝까지 도는지와 fp16 저장 · fp32 대비 점수 차이만 본다.
"""

from pathlib import Path

import pytest

torch = pytest.importorskip("torch")
# transformers는 hf_compat을 거쳐 불러온다(학과 서버 torch 2.1 호환 처리가 먼저 돌아야 한다)
pytest.importorskip("modules.hf_compat")
if not torch.cuda.is_available():
    pytest.skip("CUDA not available", allow_module_level=True)

from safetensors import safe_open  # noqa: E402
from test_export_eval import KEY, wait_done  # noqa: E402
from train_fakes import write_dataset  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.models import RegDataset  # noqa: E402
from modules.inference import JudgeEngine, Target  # noqa: E402
from modules.inference.torch_scorer import TorchScorer, TorchScorerFactory  # noqa: E402

JOB_TIMEOUT = 600.0
WORDS = ["question", "evidence", "lecture", "slide", "answer", "what", "is", "the", "a", "of"]


def build_tiny_model(directory: Path) -> Path:
    from tokenizers import Tokenizer, models, pre_tokenizers, processors
    from transformers import PreTrainedTokenizerFast, XLMRobertaConfig, XLMRobertaForSequenceClassification

    specials = ["<s>", "<pad>", "</s>", "<unk>", "<mask>"]  # XLM-R과 같은 번호(pad=1)
    vocab = {token: i for i, token in enumerate(specials + WORDS + [str(n) for n in range(100)])}
    core = Tokenizer(models.WordLevel(vocab, unk_token="<unk>"))
    core.pre_tokenizer = pre_tokenizers.Whitespace()
    core.post_processor = processors.TemplateProcessing(
        single="<s> $A </s>", pair="<s> $A </s> </s> $B </s>",
        special_tokens=[("<s>", vocab["<s>"]), ("</s>", vocab["</s>"])])
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=core, bos_token="<s>", eos_token="</s>", unk_token="<unk>", pad_token="<pad>",
        cls_token="<s>", sep_token="</s>", mask_token="<mask>", model_input_names=["input_ids", "attention_mask"])
    config = XLMRobertaConfig(
        vocab_size=len(vocab), hidden_size=32, num_hidden_layers=2, num_attention_heads=2, intermediate_size=64,
        max_position_embeddings=514, pad_token_id=1, bos_token_id=0, eos_token_id=2, num_labels=1)
    torch.manual_seed(0)
    XLMRobertaForSequenceClassification(config).save_pretrained(str(directory), safe_serialization=True)
    tokenizer.save_pretrained(str(directory))
    return directory


@pytest.fixture
def client(api, tmp_path, monkeypatch):
    test_client, factory = api  # 작업 실행기 기본 핸들러 = 실제 torch 코드
    # 시험마다 DATA_ROOT를 따로 쓴다. 공용 임시 DATA_ROOT에는 다른 시험이 남긴 exports/export-0001이 있어 겹친다.
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()
    dataset_dir = write_dataset(tmp_path / "ds-v1")
    with factory() as session:
        session.add(RegDataset(
            dataset_version="ds-v1", status="READY", contains_aihub=False, statistics={}, courses_by_split={},
            script_version="s@1", retrieval_config_version="rc-v1", validation_set_version="val-v1",
            test_set_version=None, eval_slide_version="es-v1", storage_uri=str(dataset_dir), change_note="test",
        ))
        session.commit()
    yield test_client, build_tiny_model(tmp_path / "tiny-model")
    get_settings.cache_clear()  # 다음 시험은 원래 DATA_ROOT로 다시 읽는다


def test_train_export_evaluate_with_torch(client):
    test_client, base_model = client

    r = test_client.post("/api/v1/train-jobs", headers=KEY, json={
        "dataset_version": "ds-v1", "auto_pipeline": False,
        "config_override": {"base_model": str(base_model), "epochs": 2, "seeds": [42], "batch_size": 8,
                            "grad_accum": 1, "mixed_precision": True}})
    assert r.status_code == 202, r.json()
    train_id = r.json()["data"]["job_id"]
    job = wait_done(train_id, JOB_TIMEOUT)
    assert job.status == "SUCCEEDED", (job.fault_id, job.result)
    checkpoint = Path(test_client.get(f"/api/v1/train-jobs/{train_id}", headers=KEY).json()["data"]["checkpoint_uri"])
    with safe_open(str(checkpoint / "model.safetensors"), framework="pt") as weights:
        assert all(weights.get_tensor(name).dtype == torch.float32 for name in weights.keys())

    r = test_client.post("/api/v1/export-jobs", headers=KEY, json={"train_job_id": train_id})
    assert r.status_code == 202, r.json()
    export_id = r.json()["data"]["job_id"]
    job = wait_done(export_id, JOB_TIMEOUT)
    assert job.status == "SUCCEEDED", (job.fault_id, job.result)
    result = job.result
    assert result["latency_p95_ms"] > 0
    exported = Path(result["model_uri"])
    with safe_open(str(exported / "model.safetensors"), framework="pt") as weights:
        dtypes = {weights.get_tensor(name).dtype for name in weights.keys()}
    assert dtypes == {torch.float16}
    assert (exported / "model.safetensors").stat().st_size < (checkpoint / "model.safetensors").stat().st_size * 0.6

    # fp16 변환본과 fp32 체크포인트의 점수 차이가 작아야 한다(긴 근거는 max_length에서 잘린다)
    items = [("what is the slide", "the lecture slide is the answer"), ("question", " ".join(["evidence"] * 600))]
    fp32, fp16 = TorchScorer(checkpoint, "fp32"), TorchScorer(exported, "fp16")
    try:
        for a, b in zip(fp32.score(items), fp16.score(items)):
            assert abs(a - b) < 0.05
    finally:
        fp32.close()
        fp16.close()

    check_judge_engine(exported)

    r = test_client.post("/api/v1/evaluations", headers=KEY,
                         json={"target": {"export_job_id": export_id}, "dataset_version": "ds-v1"})
    assert r.status_code == 202, r.json()
    evaluation_id = r.json()["data"]["evaluation_id"]
    job = wait_done(evaluation_id, JOB_TIMEOUT)
    assert job.status == "SUCCEEDED", (job.fault_id, job.result)
    data = test_client.get(f"/api/v1/evaluations/{evaluation_id}", headers=KEY).json()["data"]
    assert 0.0 <= data["valid_auc_fp32"] <= 1.0 and 0.0 <= data["valid_auc_fp16"] <= 1.0
    assert data["threshold"] is not None and data["roc_points"]
    assert data["latency_p95_ms"] == result["latency_p95_ms"]


class _NoLock:
    def try_acquire(self, owner):
        return True

    def release(self):
        pass

    def holder(self):
        return None


def check_judge_engine(model_dir: Path) -> None:
    """판정 엔진으로 실제 fp16 모델 적재(점검 5건 포함) → 후보 20개 판정 → 내리기."""
    import time

    engine = JudgeEngine(TorchScorerFactory(), _NoLock())
    engine.load_model(Target("export-test", str(model_dir), 0.5))
    deadline = time.monotonic() + 120
    while not engine.status()["loaded"]:
        assert engine.status()["last_error"] is None, engine.status()["last_error"]
        assert time.monotonic() < deadline
        time.sleep(0.1)
    candidates = [{"evidence_id": f"c{i}", "text": " ".join(["evidence"] * 300)} for i in range(20)]
    engine.judge("what is the slide", candidates)            # 예열
    timings = []
    for _ in range(10):
        result = engine.judge("what is the slide", candidates)
        timings.append(result["latency_ms"])
    assert len(result["ranked"]) == 20 and all(0.0 <= r["score"] <= 1.0 for r in result["ranked"])
    assert result["decision"] in ("ANSWER", "ESCALATE")
    print(f"judge latency ms (tiny model, 20 candidates): {sorted(timings)}")
    engine.shutdown()
    assert engine.status()["loaded"] is False
