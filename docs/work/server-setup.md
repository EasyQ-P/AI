# 학과 서버에 학습서버 올리기 (PROGRESS 단계 4)

> 학과 서버(ceprj, Rocky Linux, Python 3.9, 가상환경 · docker 없음)에 학습서버 API(8000)와 판정 추론 프로세스(8001)를 올리고,
> 내 PC에서 SSH 터널로 닿는지 확인한 뒤 GPU 확인 → 학습 → 변환 → 검증 평가 → 시험 서빙까지 간다.
> 1~8은 GPU를 쓰지 않는다. 9부터 GPU 0번을 쓴다. 명령은 서버에 `t26112`로 접속해서 친다.

| 위치 | 경로 |
|---|---|
| 코드 | `/home/t26112/easyq-ai` (git clone) |
| 파이썬 패키지 | `/home/t26112/easyq-ai/.pylib` (`pip --target`, 아래 이유) |
| 데이터 · 장부 · 로그 | `/home/t26112/easyq-data` (`DATA_ROOT`, design-changes 4번) |

**왜 `pip --user`가 아니라 `--target`인가:** `--user`는 `~/.local`에 깔려 같은 계정의 모든 파이썬에 적용된다. 팀 공용 계정이라 다른 사람 코드의 fastapi · pydantic 버전이 바뀔 수 있다. `--target`은 우리 폴더에만 깔리고 `PYTHONPATH`로 우리 프로세스만 쓴다. 서버에 있는 torch는 그대로 보인다.

---

## 0. 먼저 확인 (아무것도 바꾸지 않음)

```bash
python3 --version                    # 3.9.x
python3 -m pip --version
python3 -c "import torch; print(torch.__version__, torch.cuda.is_available())"   # 2.1.2 True (단계 5부터 필요)
ss -ltn | grep -E ':(8000|8001)\b'   # 아무것도 안 나와야 한다. 나오면 다른 사람이 쓰는 포트 → 멈추고 알려주기
df -h /home                          # 여유 공간
```

## 1. 코드 받기

```bash
cd /home/t26112
git clone https://github.com/EasyQ-P/AI.git easyq-ai   # 비공개 레포면 GitHub 토큰 · SSH 키 필요
cd easyq-ai
git checkout dev
```

이미 있으면 `cd /home/t26112/easyq-ai && git pull`.

## 2. 패키지 설치

```bash
cd /home/t26112/easyq-ai
python3 -m pip install --target .pylib -r trainer/requirements-server.txt
```

## 3. 데이터 폴더 · 설정

```bash
mkdir -p /home/t26112/easyq-data/{registry,jobs,logs,upload,datasets,checkpoints,exports,models,evaluations}
chmod 700 /home/t26112/easyq-data

cd /home/t26112/easyq-ai
cp .env.example .env
chmod 600 .env
```

`.env`를 열어(`vi .env`) 이렇게 맞춘다.

```
TRAINER_ENV=prod
REGISTRY_DB_URL=
DATA_ROOT=/home/t26112/easyq-data
GPU_DEVICE=0
```

API 키는 화면에 찍지 않고 바로 파일에 넣는다(원래 있던 `TRAINER_API_KEY=` 줄은 지운다).

```bash
sed -i '/^TRAINER_API_KEY=/d' .env
printf 'TRAINER_API_KEY=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
```

`GEMINI_API_KEY`는 서버에 넣지 않는다(학과 서버에서는 Gemini를 쓰지 않는다).

## 4. 실행 환경 변수 (접속할 때마다)

```bash
cd /home/t26112/easyq-ai
export PYTHONPATH=/home/t26112/easyq-ai/.pylib:/home/t26112/easyq-ai/trainer:/home/t26112/easyq-ai/retrieval/src
```

매번 치기 싫으면 `~/.bashrc`에 넣지 말고(공용 계정) `easyq-env.sh` 파일로 두고 `source easyq-env.sh`.

## 5. 레지스트리 DB 만들기

```bash
python3 -m alembic -c trainer/alembic.ini upgrade head
python3 -m alembic -c trainer/alembic.ini current     # a7d4e2c9b1f0 (head) — 12/1 기준, 마이그레이션이 늘면 바뀐다
ls -l /home/t26112/easyq-data/registry/                # registry.db
```

## 6. API 켜기 · 끄기

켜기(접속을 끊어도 돈다):

```bash
nohup python3 -m uvicorn app.main:app --app-dir trainer --host 127.0.0.1 --port 8000 \
  >> /home/t26112/easyq-data/logs/api.log 2>&1 &
echo $! > /home/t26112/easyq-data/api.pid
```

서버 안에서 확인(키 없이 → 401이면 정상, 키를 찍지 않는 확인법):

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/v1/health    # 401
```

키를 넣은 확인. 키를 `curl` 명령줄에 붙이지 않는다. 공용 계정이라 실행 중인 명령줄은 같은 계정의 다른 프로세스가 `ps`로 볼 수 있기 때문이다. `printf`는 셸 내장 명령이라 명령줄에 남지 않고, `curl -H @-`가 헤더를 표준 입력에서 읽는다.

```bash
grep '^TRAINER_API_KEY=' .env | cut -d= -f2- | { read -r KEY; printf 'X-API-Key: %s\n' "$KEY"; } \
  | curl -s -H @- http://127.0.0.1:8000/api/v1/health; echo
# {"result_code":200,...,"data":{"status":"ok","mode":"LLM_ONLY","serving_version":null,"threshold":null,"gpu_busy":false,"model_loaded":false}}
```

끄기(우리가 띄운 프로세스만):

```bash
kill "$(cat /home/t26112/easyq-data/api.pid)" && rm /home/t26112/easyq-data/api.pid
```

`pkill python` · `killall` 같은 건 쓰지 않는다(공용 계정의 다른 프로세스까지 죽는다).

## 7. 내 PC에서 SSH 터널로 확인

내 PC PowerShell에서(서버 주소 · 포트는 학과 서버 안내대로):

```powershell
ssh -N -L 8000:127.0.0.1:8000 t26112@<학과 서버 주소>
```

다른 PowerShell 창에서:

```powershell
curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:8000/api/v1/health
```

`401`이 나오면 터널 · API 모두 정상이다(키 없이 확인). 내 PC에서 로컬 API를 8000으로 켜 두었다면 먼저 끈다.

## 8. GPU 패키지 (판정 추론 · 학습 · 변환에 필요)

torch는 서버에 있는 2.1.2+cu121을 그대로 쓴다. **torch를 우리 폴더에 새로 깔면 서버 torch를 가린다** — torch를 끌고 오지 않는 패키지만 따로 폴더(`.pylib-gpu`)에 넣는다.

```bash
python3 -c "import transformers, tokenizers, safetensors; print(transformers.__version__)"   # 이미 있으면 버전만 적고 넘어간다
python3 -m pip install --target .pylib-gpu "transformers==4.46.3" "numpy<2"
PYTHONPATH=.pylib-gpu python3 -c "import torch, transformers; print(torch.__version__, transformers.__version__)"
# 2.1.2+cu121 4.46.3 — torch가 2.1.2가 아니면 .pylib-gpu에 torch가 깔린 것 → 지우고 알려주기
```

- transformers 4.46.3: Python 3.9 · torch 2.1에서 도는 버전으로 고정(9번 시험으로 확인). `numpy<2`는 torch 2.1이 numpy 1.x로 빌드돼서다.
- 4번 `PYTHONPATH` 앞에 붙인다: `export PYTHONPATH=/home/t26112/easyq-ai/.pylib-gpu:$PYTHONPATH`
- 모델 캐시를 공용 계정 홈(`~/.cache`)이 아니라 우리 폴더로: `export HF_HOME=/home/t26112/easyq-data/hf-cache`
- 둘 다 `easyq-env.sh`에 같이 넣어 둔다.

## 9. GPU 확인 (bge 없이 작은 모델로)

```bash
nvidia-smi --query-gpu=index,memory.used,memory.total --format=csv    # 0번을 다른 사람이 쓰는지 먼저 본다
CUDA_VISIBLE_DEVICES=0 python3 -m pytest -q -s trainer/tests/test_torch_gpu.py   # 노트북 RTX 4050에서는 판정 4~6 ms
```

서버에 pytest가 없으면 `python3 -m pip install --target .pylib-gpu pytest`.

## 10. 판정 추론 프로세스(8001) 켜기 · 끄기

8000과 같은 `.env`(API 키 · `DATA_ROOT`)를 읽는다. 모델은 keepalive가 올 때만 올리고, 마지막 keepalive 5분 뒤 내린다(design-changes 3번).

```bash
CUDA_VISIBLE_DEVICES=0 nohup python3 -m uvicorn app.inference_main:app --app-dir trainer --host 127.0.0.1 --port 8001 \
  >> /home/t26112/easyq-data/logs/inference.log 2>&1 &
echo $! > /home/t26112/easyq-data/inference.pid
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8001/internal/health    # 401 (키 없이)
```

끄기: `kill "$(cat /home/t26112/easyq-data/inference.pid)" && rm /home/t26112/easyq-data/inference.pid`

## 11. 학습 한 바퀴 → 시험 서빙 (API 순서)

모두 8000에 X-API-Key로 부른다(6번처럼 키를 명령줄에 붙이지 않는다). 장시간 작업은 202 + job_id → `GET /jobs/{job_id}`로 끝날 때까지 본다.

| 순서 | API | 메모 |
|---|---|---|
| 1 | `POST /datasets` | 엄윤종 데이터 폴더(`upload/<폴더>`) 등록. AI Hub 행이 있으면 `contains_aihub=true` — 내용은 열지 않는다 |
| 2 | `POST /train-jobs` | 먼저 작은 설정(epoch 1)으로 시험 학습. 첫 실행 때 bge-reranker-v2-m3(약 2.3 GB)를 `HF_HOME`에 내려받는다 — **사용자 승인 후** |
| 3 | `POST /export-jobs` | fp16 변환 → `exports/` 아래 |
| 4 | `POST /evaluations` | 검증셋 평가 → τ(FPR 4%) |
| 5 | `PUT /trial-serving` `{evaluation_id}` | 시험 서빙 켜기(design-changes 16번). `GET /health`의 mode가 CUSTOM, serving_version이 `export-NNNN` |
| 6 | `POST /judge-model/keepalive` | 적재 시작 → 몇 초 뒤 다시 불러 `loaded:true` 확인. `nvidia-smi`로 메모리 기록 |
| 7 | `POST /judgments` | 후보 20개로 응답 시간 기록(서버 안 · 터널 경유 둘 다, 목표 800 ms 이내) |

끄기: `DELETE /trial-serving` → 판정은 611 → 서비스는 LLM_ONLY. 모델은 keepalive가 끊기고 5분 뒤 내려간다.

## 12. 끝나면 PROGRESS에 적을 것

- python · pip · torch 버전, `cuda.is_available()` 결과
- 8000 · 8001 포트가 비어 있었는지
- 설치 중 오류(있었다면 메시지 앞부분)
- 서버 안 401 · 200 확인, PC 터널 401 확인
- transformers 버전, `test_torch_gpu.py` 결과와 판정 시간
- 11번: 학습 · 변환 · 평가 job_id, τ, bge 적재 GPU 메모리, 판정 응답 시간(서버 안 · 터널)

## 문제가 생기면

| 증상 | 원인 · 조치 |
|---|---|
| `TRAINER_API_KEY가 없거나 기본값` 으로 시작 안 함 | 3번의 키 넣기를 안 했다 |
| `no such table: reg_jobs` | 5번 `alembic upgrade head`를 안 했다 |
| `ModuleNotFoundError: app` · `fastapi` | 4번 `PYTHONPATH`를 안 넣었다 |
| `address already in use` | 8000을 누가 쓴다. 0번의 `ss` 확인 후 알려주기 (포트를 바꾸면 백엔드 터널도 바뀐다) |
| 8001이 `torch` · `transformers`를 못 찾음 | 8번 `.pylib-gpu`를 `PYTHONPATH`에 안 넣었다 |
| keepalive가 609 | 학습 · 평가 · 변환 작업이 GPU를 쓰는 중(잠금 파일 `{DATA_ROOT}/locks/gpu.lock`). 작업이 끝나면 다시 |
| keepalive가 600 | 8001이 꺼져 있다(10번) |
| pip가 버전을 못 찾음 · wheel 빌드 실패 | 서버 pip가 오래돼 새 wheel 형식을 못 읽을 수 있다. 오류 앞부분을 알려주기(pip를 `--user`로 올리면 계정 전체에 영향이 있어 같이 정한다) |

> 이 순서는 11/26 로컬에서 Python 3.9 · `--target` · `TRAINER_ENV=prod`로 그대로 돌려 봤다(alembic → API → 키 없이 401 · 키 넣고 200). 서버에서 다른 건 OS(Rocky)와 서버 pip 버전뿐이다.
