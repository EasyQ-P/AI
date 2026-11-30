# 학과 서버에서 판정 모델 첫 학습 → 변환 → 검증 평가 → 시험 서빙 (PROGRESS 단계 6 · 7)

> 전제: `server-setup.md`(단계 4)로 API가 서버에서 한 번 떴다. 명령은 서버에 `t26112`로 접속해서 친다.
> **데이터 내용은 화면에 찍지 않는다.** 아래 명령은 건수 · 버전 · 학습 곡선 숫자만 보여 준다.
> AI Hub가 들어간 업로드 폴더(`upload/ds-draft-5-inputs` · `ds-draft-5`)는 `cat` · `head` · 복사하지 않는다(등록 API가 서버 안에서만 읽는다).

순서: 0 GPU 확인 → 1 코드 · DB 올리기 → 2 transformers 설치 → 3 모델 내려받기 → 4 GPU 점검 → 5 API 다시 켜기 → 6 데이터셋 등록 → 7 시험 학습(1 에폭 · 시드 1개) → 8 본 학습 → 9 변환 · 검증 평가 → 10 판정 추론(8001) · 시험 서빙

---

## 0. GPU · 포트 확인 (바꾸는 것 없음)

```bash
nvidia-smi --query-gpu=index,memory.used,memory.total,utilization.gpu --format=csv
nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv   # 남이 쓰는 GPU 확인
ss -ltn | grep -E ':(8000|8001)\b'
df -h /home
```

학과 서버 가이드대로 GPU는 한 장만 쓴다. 남이 쓰고 있는 번호가 있으면 다른 번호를 `.env`의 `GPU_DEVICE`에 적는다.
학습 작업 프로세스에만 `CUDA_VISIBLE_DEVICES=<GPU_DEVICE>`가 붙는다.

## 1. 코드 · 레지스트리 DB 올리기

```bash
cd /home/t26112/easyq-ai
git fetch
git checkout dev
git pull
source easyq-env.sh                      # PYTHONPATH (server-setup.md 4번)
python3 -m pip install --target .pylib -r trainer/requirements-server.txt   # 바뀐 게 없으면 금방 끝남
python3 -m alembic -c trainer/alembic.ini upgrade head
python3 -m alembic -c trainer/alembic.ini current      # 12/1 기준 a7d4e2c9b1f0 (head)
```

API가 떠 있으면 새 코드로 다시 켠다(우리 pid만 끈다, server-setup.md 6번):

```bash
kill "$(cat /home/t26112/easyq-data/api.pid)" && rm /home/t26112/easyq-data/api.pid
```

다시 켜기는 모델을 받은 뒤 5번에서 `HF_HUB_OFFLINE=1`을 넣고 한다.

## 2. transformers 설치

`--target`은 의존 패키지를 모두 `.pylib`에 새로 깐다. 그대로 두면 numpy 2.x가 깔려, 서버 torch 2.1.2(numpy 1.x로 빌드)가
"compiled using NumPy 1.x cannot run in NumPy 2" 오류를 낸다. **서버에 이미 있는 numpy 버전으로 묶는다.**

```bash
cd /home/t26112/easyq-ai
python3 -c "import numpy, torch; print('numpy', numpy.__version__, 'torch', torch.__version__)"
python3 -c "import numpy; print('numpy==' + numpy.__version__)" > /tmp/easyq-constraints.txt

# 먼저 무엇이 깔릴지만 본다(아무것도 안 바뀜)
python3 -m pip install --dry-run --target .pylib -c /tmp/easyq-constraints.txt -r trainer/requirements-gpu-server.txt
# "Would install ... transformers-4.46.3 tokenizers-... safetensors-... huggingface-hub-... numpy-<서버와 같은 버전>" 확인

python3 -m pip install --target .pylib -c /tmp/easyq-constraints.txt -r trainer/requirements-gpu-server.txt
rm /tmp/easyq-constraints.txt

python3 -c "import numpy, torch, transformers, tokenizers, safetensors; print(numpy.__version__, torch.__version__, transformers.__version__, torch.cuda.is_available())"
```

## 3. 기반 모델 내려받기 (약 2.3 GB, Apache-2.0)

한 번만 받아 `DATA_ROOT/models/base/`에 두고, 학습은 이 폴더만 본다(학습 중 외부 접속 없음, 다시 받지 않음).
safetensors · 토크나이저 · 설정 파일만 받는다(같은 가중치의 `.bin`은 받지 않는다).

```bash
python3 - <<'EOF'
from huggingface_hub import snapshot_download
path = snapshot_download(
    "BAAI/bge-reranker-v2-m3",
    local_dir="/home/t26112/easyq-data/models/base/bge-reranker-v2-m3",
    allow_patterns=["*.json", "*.safetensors", "sentencepiece.bpe.model", "*.txt"],
)
print(path)
EOF
du -sh /home/t26112/easyq-data/models/base/bge-reranker-v2-m3
ls /home/t26112/easyq-data/models/base/bge-reranker-v2-m3   # model.safetensors · tokenizer.json · config.json ...
```

`model.safetensors`가 없으면 멈추고 알려 준다(`.bin`만 있는 경우, 읽는 방법을 같이 정한다).

## 4. GPU 점검 (가짜 문장 2쌍, 데이터 안 씀)

```bash
CUDA_VISIBLE_DEVICES=0 HF_HUB_OFFLINE=1 python3 - <<'EOF'
import time, torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer
p = "/home/t26112/easyq-data/models/base/bge-reranker-v2-m3"
tok = AutoTokenizer.from_pretrained(p)
model = AutoModelForSequenceClassification.from_pretrained(p, num_labels=1).cuda().eval()
x = tok(["what is a heap?"] * 20, ["a heap is a tree-based structure."] * 20, truncation="only_second",
        max_length=512, padding=True, return_tensors="pt").to("cuda")
with torch.no_grad(), torch.autocast("cuda", dtype=torch.float16):
    model(**x); torch.cuda.synchronize(); t = time.time(); out = model(**x).logits; torch.cuda.synchronize()
print("logits", tuple(out.shape), "ms", round((time.time() - t) * 1000, 1),
      "GB", round(torch.cuda.max_memory_allocated() / 2**30, 2))
EOF
```

`logits (20, 1)`이 나오면 된다. `CUDA_VISIBLE_DEVICES`는 0번에서 확인한 빈 GPU 번호로 바꾼다.

우리 학습 · 변환 · 평가 · 판정 코드를 작은 가짜 모델로 한 바퀴 돌리는 시험도 있다(bge · 데이터 안 씀, 노트북 RTX 4050에서 판정 4~6 ms):

```bash
CUDA_VISIBLE_DEVICES=0 python3 -m pytest -q -s trainer/tests/test_torch_gpu.py   # 없으면 python3 -m pip install --target .pylib pytest httpx (httpx는 시험 클라이언트용)
```

## 5. API 다시 켜기 · 호출 도우미

```bash
cd /home/t26112/easyq-ai && source easyq-env.sh
export HF_HUB_OFFLINE=1      # 학습 작업 프로세스에도 물려 간다(외부 접속 안 함)
nohup python3 -m uvicorn app.main:app --app-dir trainer --host 127.0.0.1 --port 8000 \
  >> /home/t26112/easyq-data/logs/api.log 2>&1 &
echo $! > /home/t26112/easyq-data/api.pid
```

키를 명령줄에 남기지 않는 호출 함수(이 접속 창에서만 쓴다, server-setup.md 6번과 같은 이유):

```bash
api() {  # 사용: api GET /health  |  api POST /train-jobs '{"...":...}'
  local method=$1 path=$2 body=${3:-} hdr
  hdr=$(umask 077; mktemp)
  grep '^TRAINER_API_KEY=' .env | cut -d= -f2- | { read -r k; printf 'X-API-Key: %s\n' "$k"; } > "$hdr"
  if [ -n "$body" ]; then
    printf '%s' "$body" | curl -s -X "$method" -H @"$hdr" -H 'Content-Type: application/json' --data-binary @- \
      "http://127.0.0.1:8000/api/v1$path"
  else
    curl -s -X "$method" -H @"$hdr" "http://127.0.0.1:8000/api/v1$path"
  fi
  rm -f "$hdr"; echo
}
api GET /health
```

기본 학습 파라미터의 기반 모델을 내려받은 폴더로 바꾼다(이력으로 남는다, 7.4.11):

```bash
api PUT /train-configs/default '{"config": {"base_model": "/home/t26112/easyq-data/models/base/bge-reranker-v2-m3"}}'
api GET /train-configs/default
```

## 6. 데이터셋 등록 (7.4.2)

엄윤종 최종 데이터셋 폴더(`upload/` 아래)를 등록한다. 시험셋(test.jsonl)이 아직 없어도 등록되고, 그 데이터셋은 `auto_pipeline=false` 학습만 된다.

```bash
api POST /datasets '{"source_dir": "/home/t26112/easyq-data/upload/<최종 폴더>", "script_version": "<엄윤종 스크립트 버전>", "retrieval_config_version": "rc-v1", "change_note": "첫 학습용 최종 데이터셋"}'
api GET /datasets
```

601이 나오면 `data.errors`의 파일 · 줄 · 이유만 보고 엄윤종에게 전달한다(행 내용은 찍지 않는다).

## 7. 시험 학습 (1 에폭 · 시드 1개, 약 수 분)

torch 학습 코드(`modules/train/torch_backend.py`)는 로컬 · CI에 torch가 없어 여기서 처음 돈다. 작게 먼저 돌린다.

```bash
api POST /train-jobs '{"dataset_version": "ds-v1", "auto_pipeline": false, "memo": "시험 학습", "config_override": {"epochs": 1, "seeds": [42]}}'
# {"job_id":"train-0001","status":"QUEUED"}
watch -n 10 "nvidia-smi --query-gpu=index,memory.used,utilization.gpu --format=csv,noheader"   # 다른 창에서, Ctrl+C로 끝
api GET /train-jobs/train-0001     # status · progress · curve(valid_auc) · checkpoint_uri
tail -n 30 /home/t26112/easyq-data/jobs/train-0001/worker.log   # 실패했을 때만(오류 앞부분)
```

볼 것(PROGRESS에 적기): 끝났는지(SUCCEEDED), 1 에폭 걸린 시간(`created_at` → `finished_at`), GPU 최대 메모리, `valid_auc`,
`config.pos_weight`(약 2.7 근처인지), `checkpoint_uri` 폴더 크기(`du -sh`).

## 8. 본 학습 (11/30 월)

시험 학습이 되면 기본값(3 에폭 · 시드 42 · 43 · 44 · 조기 종료)으로 돌린다. 학습률 · 어려운 오답 수 격자(3 × 3, ch04 4.3)는
이 결과를 본 뒤 `config_override`로 하나씩 돌린다(GPU 작업은 한 번에 하나, 609).

```bash
api POST /train-jobs '{"dataset_version": "ds-v1", "auto_pipeline": false, "memo": "첫 본 학습, ch04 초기값"}'
api GET /train-jobs/train-0002
```

`result.train`에 시드별 `valid_auc`와 평균 · 표준편차가 남는다(`api GET /jobs/train-0002`).

## 9. fp16 변환 · 검증셋 평가 (7.4.15 · 7.4.12)

```bash
api POST /export-jobs '{"train_job_id": "train-0002"}'          # {"job_id":"export-0001",...}
api GET /jobs/export-0001                                        # SUCCEEDED · result.model_uri(exports/ 아래)
api POST /evaluations '{"target": {"export_job_id": "export-0001"}, "dataset_version": "ds-v1", "with_baselines": false}'
api GET /evaluations/eval-0001                                   # 검증셋 AUC · fp32 대비 하락 · τ(FPR 4%) · precision_ok
```

시험셋 지표 · 베이스라인은 시험셋이 나온 뒤 붙인다(지금은 검증셋만).

## 10. 판정 추론(8001) 켜기 · 시험 서빙

8000과 같은 `.env`(API 키 · `DATA_ROOT`)를 읽는다. 모델은 keepalive가 올 때만 GPU에 올리고, 마지막 keepalive 5분 뒤 내린다(design-changes 3번).
학습 · 평가 · 변환 작업이 GPU를 쓰는 동안에는 keepalive가 609다(공용 잠금 `{DATA_ROOT}/locks/gpu.lock`).

```bash
cd /home/t26112/easyq-ai && source easyq-env.sh && export HF_HUB_OFFLINE=1
CUDA_VISIBLE_DEVICES=0 nohup python3 -m uvicorn app.inference_main:app --app-dir trainer --host 127.0.0.1 --port 8001 \
  >> /home/t26112/easyq-data/logs/inference.log 2>&1 &
echo $! > /home/t26112/easyq-data/inference.pid
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8001/internal/health   # 401(키 없이)이면 떠 있다
```

시험 서빙 켜기(design-changes 16번, 팀 시험 · 시연 전용) → 적재 → 판정 시간:

```bash
api PUT /trial-serving '{"evaluation_id": "eval-0001"}'
api GET /health                        # mode CUSTOM · serving_version export-0001 · model_loaded false
api POST /judge-model/keepalive        # loading true → 몇 초 뒤 다시 불러 loaded true
nvidia-smi --query-gpu=index,memory.used --format=csv,noheader    # bge fp16 적재 메모리 기록
api POST /judgments '{"request_id": "t-1", "question": "what is a heap?", "candidates": [{"evidence_id": "e1", "evidence_type": "DOCUMENT", "text": "a heap is a tree-based structure."}]}'
```

판정 시간은 후보 20개로 다시 재고, 백엔드와 함께 터널 경유 시간도 잰다(목표 800 ms 이내). 질문 · 근거는 위처럼 지어낸 문장만 쓴다.

끄기: `api DELETE /trial-serving` → 판정 611 → 서비스는 LLM_ONLY. 8001 프로세스 끄기는
`kill "$(cat /home/t26112/easyq-data/inference.pid)" && rm /home/t26112/easyq-data/inference.pid`.

## 문제가 생기면

| 증상 | 원인 · 조치 |
|---|---|
| `compiled using NumPy 1.x cannot run in NumPy 2` | 2번 numpy 고정을 빼고 설치했다. `.pylib/numpy*`를 지우고 2번을 다시 |
| `CUDA out of memory` | `config_override`에 `{"batch_size": 8, "grad_accum": 4}`(실효 배치 32 유지). 그래도 나면 다른 사람이 같은 GPU를 쓰는지 0번 확인 |
| 작업이 바로 FAILED, `OSError ... bge-reranker-v2-m3` | 5번 기반 모델 경로 PUT을 안 했거나 경로 오타. `HF_HUB_OFFLINE=1`이라 이름으로는 못 받는다 |
| 609 | 이미 GPU 작업이 돈다. `api GET "/jobs?status=RUNNING"` |
| `Truncation error ... only_second` | 질문만으로 512토큰을 넘는 행이 있다. 오류 앞부분만 알려 주기 |
| keepalive가 600 | 8001이 꺼져 있다(10번) |
| 8001 로그에 `OSError ... model` | 변환본 폴더(`exports/…`)를 못 읽음. `api GET /trial-serving`의 model_dir 확인 |
| 중단하고 싶다 | `api DELETE /train-jobs/train-000N` → 현재 배치를 마치고 CANCELLED |
