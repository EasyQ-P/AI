# 작업 진행 기록

> Claude Code · Codex 공통. 작업을 시작할 때 먼저 읽고, 단계를 끝낼 때마다 갱신한다(AGENTS.md "에이전트 작업 규칙").
> 체크: `[ ]` 할 일 · `[~]` 진행 중 · `[x]` 끝. 담당 표에 없는 파일은 고치기 전에 "질문"에 적는다.

## 지금 작업: 학습서버 본체(trainer) — 목표 12/1(화), 점검 v0.3 12/2

### 11/27 정한 우선순위 · 일정
1. **서비스는 우리 모델 없이도 돈다(LLM_ONLY)** — 프론트 · 백엔드가 먼저 시험할 수 있게 하는 것이 1순위. R3 검색 · R4 판정 호출 · 답변 생성은 백엔드 담당(이미 dev-현준 `7733f82`에 있음). AI 담당은 학습서버 API · `retrieval` 패키지 · LLM_ONLY 프롬프트(`llm-only-v1`) · 판정 모델.
2. **판정 모델을 학과 서버에서 11/30(월)까지 학습시킨다.**

| 날짜 | 할 일 |
|---|---|
| 11/27(금) | 3b Codex 시작(`feature/dataset-register`), 서버 확인(아래 단계 4) |
| 11/28(토) | 3b 리뷰 · 커밋. ch04 · 7.4.6~7.4.9 읽고 학습 코드(`build_pairs` · `train`) 계획 → 구현, 7.4.7 · 7.4.8을 작업 실행기에 연결 |
| 11/29(일) | 단계 4 서버 올리기, bge-reranker-v2-m3 내려받기(약 2.3 GB, 사용자 승인 후), 작은 데이터로 시험 학습 |
| 11/30(월) | 엄윤종 최종 데이터셋 등록(7.4.2) → 전체 학습 |

- 검증셋은 월요일 전에 될 것으로 봄(11/27 최의찬). 늦으면 그때 고정 epoch · 임시 검증셋 중 정한다.

**서비스 우선 항목(12/2~12/3까지)** — 백엔드 · 프론트 레포 조사(11/27, dev-현준 `7733f82`) 결과
- [x] 1-1 BM25 IDF 범위 차이(11/28 측정, 차이 작음 → 아래 "다음 할 일"): 학습(`scripts/search` `HybridSearcher`)은 전체 강의로 IDF를 구하고 `allowed_ids`로 거름, 백엔드 `PostgresSearch`는 강의 하나 안에서 `tsvector('simple')`로 구함. rc-v1 결과 파일 · 캐시된 벡터로만 차이를 재고(내용 출력 없이 숫자만), 맞춘다면 학습 쪽을 강의 단위로. `to_tsvector('simple')`가 기호 섞인 Kiwi 토큰(C++, O(n))을 쪼개지 않는지도 확인
- [x] 1-2 LLM_ONLY 프롬프트(12/1 `retrieval/src/retrieval/prompts.py`, 패키지 0.2.0, 브랜치 `feature/prep-v03`. 문구는 백엔드 `JUDGE_SYSTEM`과 똑같이 `llm-only-v1`, `get_llm_only_prompt(version)` · `build` · `parse`. 태그 `retrieval-v0.2.0`은 머지 · 사용자 승인 뒤): 지금은 백엔드 `worker/easyq_worker/qa.py`의 `JUDGE_SYSTEM` · τ_LLM 임시 70. `retrieval` 태그 때 그대로 `retrieval`(prompts 모듈, `llm-only-v1`)로 옮기고 백엔드가 불러 씀. 버전은 바꾸지 않고 새로 만든다(v2). τ_LLM은 단계 6에서 검증셋으로 잰다
- [x] 1-3 `retrieval-v0.1.0` 태그(12/1 push, dev `bfba73e`. af39668 이후 retrieval 변경은 search.py 입력 검사뿐). 백엔드는 지금 커밋 `af39668`에 고정(오래됨)
- [~] 1-4 기록 · 재생(record/replay) 시험(백엔드에 `PROVIDER_MODE` live/record/replay가 이미 있음 → 남은 것은 강의 · 질문 고르기, 최의찬): 강의 하나 + 질문 몇 개로 LLM API를 한 번만 부르고 응답을 저장해 반복 시험(비용 절감). 강의 · 질문 고르기
- 그 밖에 백엔드에 알릴 것: 기본 `retrieval_version="easyq-v0.3-768-c800-o100"` → rc-v1으로, 7.4.28 클라이언트 없음

**백엔드 회신(11/28) 반영**
- R3 · R4는 백엔드, AI는 검토. dev-현준 → dev PR이 열리면 AI가 R3 · R4 코드(검색 · 판정 호출 · 프롬프트 · τ 단위 · 교안 입력) 검토 후 병합
- 판정 모델 없이 LLM_ONLY로 이미 동작. 녹화 · 재생(`PROVIDER_MODE` live/record/replay)도 백엔드에 있음 → 기본값 replay 제안
- **1-1 갱신:** 백엔드가 `to_tsvector` 대신 `retrieval` 토큰 · 위치로 tsvector를 직접 만든다(토큰은 같아짐). **IDF는 강연별 유지** → 학습 데이터(rc-v1, 전체 강의 IDF)와의 차이를 **월요일 학습 전에** 잰다
- τ_LLM 단위는 0~100 점수로 통일하되 **값은 0~101**(101 = 모두 이관, 4.3) — 백엔드는 "오타"로 봤으니 정정해 알릴 것(design-changes 10번). 모델 ID `claude-sonnet-5-5` 고정(11번)
- 7.4.28 형식 v0.7에서 받음. 레포 셋 유지 합의
- 키 · 단가 · `.env` 안내: 최의찬 정리 중(유료 API 키는 최의찬이 개인 메시지로 전달)
- 교안 언어: 학습 · 검증 영어 원문, 시험셋 교안만 한국어 번역 제안(design-changes 12번, 엄윤종 회신 대기). 시험셋 없이 먼저 학습(9번)

설계서와 달라지는 점은 `docs/work/design-changes.md`에 모은다(팀 공유용).

### 정해진 결정
| 항목 | 결정 | 근거 |
|---|---|---|
| Python | trainer · retrieval은 3.9 문법(`Optional[X]`, `list[...]` OK, `X \| None` · `zip(strict=)` · `match` 금지) | 학과 서버 3.9 (PR #4) |
| 레지스트리 DB | **SQLite 파일**(학과 서버, DB 서버 미사용). SQLAlchemy · Alembic, PostgreSQL 전용 기능 금지 → `REGISTRY_DB_URL`만 바꾸면 RDS로 이전 가능. DB에 쓰는 건 API 프로세스만(작업은 진행 상황을 파일로) | 학과 서버 규칙 "웹/DB는 AWS" (2026-11-26 결정, 팀 합의 대기) |
| 학습서버 API | 학과 서버 `127.0.0.1:8000`, SSH 터널 전용, 상시 실행(GPU 미사용) | 설계 7.4 그대로 |
| 판정 추론 | `127.0.0.1:8001`, **강연 중에만 GPU에 적재**, 없으면 서비스가 LLM_ONLY | GPU 독점 금지 (제안, 팀 합의 대기) |
| GPU | 0번만(`CUDA_VISIBLE_DEVICES=0`), GPU 작업은 한 번에 하나(609) | 서버 가이드 · 설계 |

### 담당
| 파일 | 담당 |
|---|---|
| `trainer/app/db/*` · `trainer/migrations/*` · `trainer/app/jobs/*` | Claude |
| `trainer/app/api/health.py` · `datasets.py` · `jobs.py` · `faults.py`, `trainer/app/core/timefmt.py`(새로), `trainer/modules/dataset/*`, 해당 테스트 | Codex (아래 "단계 3 작업 설명") |
| `docs/work/PROGRESS.md` | 둘 다 (자기 칸만) |

### 단계
- [x] 1. 레지스트리 DB: `reg_` 테이블 10개(8.2.38) 모델 · 첫 마이그레이션 · SQLite 테스트 (Claude, 브랜치 `feature/registry-db`)
  - `trainer/app/db/models.py`(JSON은 PG에서만 JSONB, 상태는 CHECK, 시각은 UTC aware), 마이그레이션 `20261126_4d5f3a7aaa3d`(upgrade · check · downgrade 확인), 테스트 `trainer/tests/test_registry_db.py`
  - 기본 주소: `REGISTRY_DB_URL`이 비면 `{DATA_ROOT}/registry/registry.db`. SQLite는 접속마다 foreign_keys · WAL · busy_timeout
  - 주의: 테이블 간 relationship을 두지 않아 한 세션에서 부모 · 자식을 같이 넣을 때는 부모를 먼저 flush
- [x] 2. 작업 실행기(runner 자체): 202 + job_id, GPU 잠금(609), 중단, 재시작 후 정리, 자기 프로세스만 관리. **API 연결은 미완료** — 장시간 작업 POST(7.4.6~ 등)는 아직 600 뼈대, 핸들러는 단계 6에서 넣는다 (Claude, 브랜치 `feature/job-runner`, #7 위에 쌓음)
  - `app/jobs/runner.py` `JobRunner.submit/cancel/poll/start/stop`, 모듈 함수 `submit_job` · `cancel_job` · `start` · `stop`(main.py lifespan에서 시작 · 종료)
  - 작업마다 자식 프로세스 `python -m app.jobs.worker <job_dir> <모듈:함수>`. 핸들러는 `JobContext`를 받아 `check_cancel()` · `report(...)`, 보류는 `raise JobHeld("below_target")`
  - 파일: `{DATA_ROOT}/jobs/{job_id}/` payload.json · status.json · cancel · pid · worker.log. DB 반영은 API의 poll(기본 2초)만
  - 실패하면 종류별 장애 코드(수집 602 · 학습 606 · 평가 607 · 변환 604)로 `modules.fault.record_fault`(reg_faults + `logs/fault-날짜.jsonl`)
  - `DEFAULT_HANDLERS`는 비어 있다 → 지금 제출하면 600. 단계 6에서 학습 · 평가 · 변환 모듈을 여기에 넣는다. 시험용 핸들러는 `app/jobs/sample.py`
  - 서버를 켜려면 먼저 `alembic upgrade head`(reg_jobs가 없으면 시작 때 실패)
- [x] A. slides-v4 비교 · 맞춤: 엄윤종 `scripts/data/ocw_slide_chunks.py`(`origin/feature/dataset`) ↔ `retrieval.chunk_slides` 조각 수 · 경계 (Claude, 브랜치 `feature/slides-v4-compare`, 3a · 4와 동시에)
  - 결과(11/26, 코드 읽기 + slides-v4 결과 2377쪽 · 2634조각으로 측정, 원본 PDF · bge 토크나이저 없이):
    - **rc-v1 데이터는 다시 만들 필요 없음.** 검증 후보 · 어려운 오답은 `scripts/search/common.py`가 엄윤종 slides-v4 결과 파일(`search_pack/index/slides-v4/*.jsonl`)을 그대로 읽어 만들었다. `chunk_slides`는 쓰지 않았다.
    - **서비스 쪽 `retrieval.chunk_slides`가 slides-v4와 다르다**(학습 · 서비스 조각 불일치): ① 깨진 줄 판정에서 2글자 이하 기호 토큰(=, +, {)을 빼지 않아 slides-v4가 남긴 줄 92개(80쪽)를 더 지움 ② 긴 쪽(192쪽, 8%)을 문단 → 문장 → 토큰이 아니라 토큰 400개 창으로 자르고 겹침도 단어 경계를 안 봄 ③ 글상자 줄 잇기 · 줄 끝 하이픈 잇기 · 쪽 번호 · OCW 안내문 · 저작권 줄 · 제3자 표시 제거가 없음(지금은 "호출하는 쪽이 한다") ④ 최소 글자 수를 공백 정리 전에 셈
    - **맞춤(11/26):** `retrieval.chunk_slides`를 slides-v4 규칙 그대로 다시 씀. 쪽 = 글상자 목록(글자열이면 빈 줄로 나눔), `chunk_slides_with_stats`(slides-v4 stats와 같은 집계), MIT OCW 전용 `OCW_STRIP_PATTERNS`(6.172 저작권 줄) · `OCW_DROP_PATTERNS`(제3자 표시)는 선택, 겹침은 max의 절반 미만
    - **확인:** 실제 bge 토크나이저로 엄윤종 함수와 나란히 돌림 → 2377쪽 2377쪽 같음, 이웃 3쪽을 합친 긴 쪽 794개(나눠진 것 235)도 모두 같음. 엄윤종 함수가 slides-v4 결과를 그대로 다시 만드는 것도 확인(2185/2185)
    - **백엔드에 알릴 것:** 교안을 넣을 때 쪽마다 글상자 목록(pymupdf `get_text("blocks", sort=True)`의 글 블록, PPTX는 슬라이드 문단)으로 넘겨야 학습 데이터와 같은 조각이 나온다. 글자열로 넘기면 빈 줄 기준으로만 나뉜다. 서비스 교안에는 OCW 패턴을 넘기지 않는다
    - **엄윤종에게 제안:** `ocw_slide_chunks.py`가 `retrieval.chunking`(`page_paragraphs` · `chunk_slides_with_stats` · OCW 패턴)을 불러 쓰면 규칙이 한 곳에만 있게 된다(PDF · zip 읽기만 스크립트에 남김)
  - A-2. ~~다르면 검증 후보 · 어려운 오답 다시 만들기~~ → 필요 없음(위)
  - A-3. 검증 480 검수 — 엄윤종 단독 전수 확인(설계서 3.3.1, 11/27 결정, 최의찬 할 일에서 뺌). 어려운 오답 2,100건(대본 1,719 + 교안 381)은 rc-v1 그대로 사용(재생성 불필요, 엄윤종 정정)
- [x] 3. 기본 API: 3a 조회(7.4.1 · 7.4.3 · 7.4.4 · 7.4.24 · 7.4.25 · 7.4.27) → 3b 데이터셋 등록(7.4.2) (Codex, 브랜치 `feature/basic-api`)
  - [x] 3a(11/26): Codex 구현 → Claude 리뷰 · 수정(DB 쓰는 핸들러를 `async def` → `def`로, 이벤트 루프 막힘 방지). `app/core/timefmt.py`(`to_kst_iso`), 테스트 `trainer/tests/test_api_read.py`
  - 시험 설정: `conftest.py`가 `DATA_ROOT`를 임시 폴더로 바꾸고 `api` fixture(임시 SQLite + 마이그레이션)를 둔다. API 시험은 이 fixture를 쓴다(실제 레지스트리를 건드리지 않게)
  - Codex 실행 메모: Codex는 git 기록을 쓸 수 없다 → Claude가 `dev`에서 worktree(`.claude/worktrees/<이름>`)를 만들고 Codex는 파일만 고친다. 커밋은 Claude가 리뷰 후
  - [x] 3b 데이터셋 등록(7.4.2) + 7.4.28 GET /eval-slide-chunks (11/28, 브랜치 `feature/dataset-register`): Codex 구현 → Claude 리뷰 · 수정
    - 코드: `modules/dataset`(`validate_dataset` · `register_validated_dataset` · `build_eval_slide_chunks`), `app/api/datasets.py` · `eval_slide_chunks.py`, 마이그레이션 `8b7f2e1c9a4d`, 테스트 `trainer/tests/test_dataset_register.py`
    - Claude 수정(11/28): ① **시험셋 선택**(design-changes 9번) — test.jsonl이 없으면 `test_set_version = null`, 목록 · 상세는 outer join ② 버전 재사용 내용 해시에서 행의 `dataset_version` 꼬리표 제외 ③ 3.3.3 정답 근거 검사 보강(ANSWERABLE만, `gold_in_candidates` = 정답 근거 유무) ④ `from __future__ import annotations` 제거(ruff가 `X | None` 표기를 요구해\| None`을 요구해 3.9 규칙과 충돌)
    - 테스트 실행 메모: 메인 체크아웃의 `.venv`를 worktree에서 쓰면 메인 코드를 불러온다 → `PYTHONPATH=<worktree>/trainer;<worktree>/retrieval/src`로 실행
    - ~~알려진 문제: `test_job_runner.py` 간헐 실패~~ → 11/28 원인 확인 · 수정: Windows에서 API가 `status.json`을 읽는 순간 worker의 `os.replace`가 거부됨(WinError 5). `write_json_atomic`이 Windows에서만 짧게 다시 시도(학과 서버 Linux는 해당 없음)
    - 11/27 결정:
      - C4 `chunk_key = source_key`. `course_id`는 행에 있으면 그대로, 없으면 `lecture_id.rsplit("_",1)[0]`(3.3.3 `6.006_S20_L01` → `6.006_S20`). 검증 · 시험 강좌가 아니면 601. `meta.json` 기준값(5 · 0.8 · 0.3)이 설계와 다르면 601. 7.4.28 `match_rule`은 설계 이름(ngram · chunk_overlap · session_ratio)으로 내보냄
      - C5 임시 폴더 복사 → DB 커밋 뒤 이름 바꾸기, 실패 시 정리. `upload/` 밖(`resolve()` 후 검사) 601
      - C6 `reg_datasets.status IN ('READY','ARCHIVED')` CHECK, 마이그레이션 추가
- [x] 4. 학과 서버 1차 올리기: `docs/work/server-setup.md`(`pip --target`, API 실행, SSH 터널 확인) (최의찬 + Claude, 바로 시작 가능)
  - 서버 확인(11/27): Python 3.9.21 · torch 2.1.2+cu121 · CUDA 사용 가능 · pip 25.3 · GPU RTX 4500 Ada 24 GB × 2(둘 다 거의 비어 있음) · `/home` 여유 5.4 TB · **외부 인터넷 됨**(huggingface.co 응답 200 → 모델을 서버에서 바로 내려받을 수 있음). transformers는 Python 3.9 · torch 2.1.2와 맞는 버전으로 고정 필요(단계 6 전에 확인)
- [x] 5. 판정 추론 서버(:8001): 사전학습 bge-reranker fp16, 적재 임대(lease) 방식, 800 ms 측정 (Claude, 4 · 관리자 · 팀 답변 후)
  - [x] 5-A. 추론 핵심(11/30, 브랜치 `feature/inference-core`, Claude + GPU 잠금 Codex): 
    - `modules/inference.JudgeEngine`: keepalive마다 임대 5분 연장 · 없으면 백그라운드 적재 · 만료되면 내림. 다른 버전은 기존 모델로 판정을 이어가며 나란히 올려 시험 질문 5건 점검 뒤 교체(실패 시 기존 유지 · 605 한 번 기록), 세대 번호로 늦은 적재 무시, 채점은 한 번에 한 배치(밀리면 최대 0.3초만 기다리고 611)
    - 8001 `app/inference_main`: `/internal/keepalive` · `/internal/score` · `/internal/health`(X-API-Key 필요 — 서버를 다른 사용자와 같이 씀), 8000 → 8001은 `app/serving.InferenceClient`(urllib, 짧은 제한 시간)
    - API: `POST /judge-model/keepalive`(R1, 서빙 설정 없음 · LLM_ONLY면 200 `{loaded:false, loading:false, expires_at:null}`, GPU 작업 중 미적재면 609, 8001 응답 없으면 600) · `POST /judgments`(7.4.26, 요청 시각부터 800 ms − 0.1초 예산, 판정 불가는 611 **HTTP 503**(백엔드 mock과 같게), evidence_id 중복 · 후보 0개/21개 · 종류 오류는 603) · `GET /health`(model_loaded는 8001에 0.3초로 물어 서빙 버전과 같을 때만 true)
    - GPU 공용 파일 잠금 `app/core/gpu_lock.py`(`{DATA_ROOT}/locks/gpu.lock`): 작업 프로세스는 작업 내내, 추론 프로세스는 모델이 올라가 있는 동안 잡는다 → 강연 중 학습 시작 609 · 학습 중 적재 609 (Codex 11/27 C1 해결)
    - 노트북 GPU: 작은 모델로 적재 · 점검 · 후보 20개 판정 4~6 ms. **bge 실제 지연은 학과 서버에서 측정**
    - 지금은 정식 배포(reg_deployments CUSTOM)만 서빙 대상 → 시험셋 전에는 5-B 시험 서빙이 필요
    - Codex 구현 검토(11/30) 반영: 적재 스레드가 끝나고 GPU 메모리를 비운 뒤에만 잠금 해제 · 교체 중 원래 버전으로 돌아오면 진행 중 교체 취소 · 판정 · 선택은 반올림 전 점수로. 고려할 것(안 고침): 작업 제출의 잠금 확인과 작업 프로세스의 잠금 획득 사이에 keepalive가 끼면 202 뒤 작업이 "GPU busy"로 FAILED(GPU 중복 사용은 막힘, 강연 시작과 학습 제출이 겹칠 때만)
  - [x] 5-B. 시험 서빙(사용자 11/30 결정 A, 브랜치 `feature/trial-serving`, Codex 구현 · Claude 검토 · 시험): design-changes 16번
    - `PUT /trial-serving {evaluation_id}` · `GET` · `DELETE`(AI 담당자 전용, 백엔드는 부르지 않음). 켜는 조건: 평가 작업 SUCCEEDED, 대상 export 작업 SUCCEEDED, `precision_ok` true, τ 0~1, 변환본이 `DATA_ROOT/exports` 안
    - `reg_trial_serving`(id=1 한 행, 마이그레이션 `a7d4e2c9b1f0`). `current_serving`: 정식 배포 행이 하나라도 있으면 정식 배포, 없으면 시험 서빙, 둘 다 없으면 LLM_ONLY
    - 켜져 있으면 백엔드가 부르는 `/judgments` · keepalive · `/health`가 그대로 이 모델을 씀(모델 이름 `export-NNNN`)
    - 서버에서 쓰는 순서: 학습 → `POST /export-jobs` → `POST /evaluations` → `PUT /trial-serving` → 백엔드와 시간 맞춰 강연 열기 → 끝나면 `DELETE /trial-serving`
  - 백엔드에 알릴 것(12/1 메시지 작성, 최의찬 전송): ① worker `judge()`가 HTTP 503 본문을 읽지 못해 611이 ERROR로 기록됨(`urllib.error.HTTPError` 본문 파싱, 공용 `TrainerClient`처럼) ② worker가 쓰는 `retrieval` 고정 커밋을 학습과 같은 버전으로
  - 백엔드 v1.4 요청(11/27 수락, design-changes 3번): R1 `POST /judge-model/keepalive` → `{loaded, loading, expires_at}`(워커가 LIVE 강의가 있는 동안 1분마다, 마지막 요청 5분 뒤 해제, GPU 작업 중이면 609) · R2 `/health`에 `model_loaded`(**11/27 반영**, `status`는 미적재여도 `ok`) · R3 7.4.26은 적재 안 됐으면 바로 611
  - Codex 검토(11/27): A1 `/health`의 `model_loaded`는 지금 API 프로세스(8000) 자기 메모리를 본다 → 8001에 짧은 제한 시간으로 물어보는 방식으로 바꾸기 · C1 학습 작업과 판정 모델이 같은 GPU를 쓰지 않도록 8000 · 8001 공용 잠금(파일 잠금) + 강연 중 학습 요청 우선순위 정하기 · C3 keepalive API 추가 시 `test_routes.py` "28개" 갱신
  - [x] 5-1. LLM_ONLY 판정 프롬프트 `llm-only-v1`(12/1 `retrieval.prompts`로 옮김, 위 1-2. τ_LLM 값은 검증셋 · 베이스라인 ③에서): 서비스 대체 판정과 베이스라인 ③이 같은 프롬프트(τ_LLM). 원본 위치 제안 `retrieval` 패키지 (Claude + 팀)
- [~] 6. 학습 한 바퀴: 학습 → 평가 → fp16 변환 → 등록 → 서빙 전환 · 롤백 (Claude, 테스트 Codex) — **엄윤종 최종 데이터셋** · 3b · 5 · 5-1 필요
  - [x] 6-1. 학습 코드(11/28, 브랜치 `feature/dataset-register`, Claude): `modules/train`
    - `pairs.py` `build_pairs`(어려운 오답은 `pair_id` 끝 `:hn{순위}`로 순위 판단, `hard_negatives`개까지, `pos_weight` = 음성/양성 쌍) · `build_eval_questions`(정답 근거가 후보에 없는 답변 가능 질문 제외)
    - `loop.py` `train`: 시드마다 에폭 → 검증 질문 단위 AUC(후보 최고 로짓) → patience 조기 종료(**0이면 끝까지**) → 시드별 최고 에폭 저장 → 최고 시드를 `{DATA_ROOT}/checkpoints/{job_id}/checkpoint/`(+ `train_meta.json`)로, 나머지 시드 폴더 삭제. **valid_loss는 질문 단위 BCE**(설계에 정의 없음, AUC와 같은 단위로)
    - `torch_backend.py`: AutoModelForSequenceClassification(num_labels=1), only_second 자르기 · dynamic padding, BCEWithLogits(pos_weight), AdamW(bias · LayerNorm 제외 decay), 선형 warmup, CUDA면 fp16 autocast + GradScaler, fp32 저장. CI에는 torch가 없어 시험 안 됨 → 11/30 노트북 GPU에서 확인(아래 6-4)
    - `job.py` `run_train_job`(작업 실행기 `DEFAULT_HANDLERS["train"]`), `config.py` 기본값 · 범위
    - API: 7.4.7(202, request_id 멱등, 데이터셋 없음 613 · ARCHIVED 603 · 범위 밖 603 · init_from은 DATA_ROOT 안 폴더만, **auto_pipeline=true는 시험셋 없으면 603**, 12/8 구현 — 6-6 참고) · 7.4.8(`metrics` · `deployable`은 result에서, `error_code`는 fault 코드) · 7.4.9(**중단 접수만 하고 CANCELLED 응답**, 실제 상태는 7.4.8 — C10 이렇게 정함) · 7.4.10 · 7.4.11(보낸 키만 바꿈, 이력 행 보존)
    - 테스트: `test_train_module.py` · `test_train_api.py`(가짜 백엔드 `tests/train_fakes.py`로 실제 작업 프로세스까지)
  - [x] 6-2. 학과 서버 첫 학습 → 시험 서빙: **`docs/work/server-train.md`** 순서대로(**12/3 바뀜: 직접 설치 안 함.** 서버 패키지 그대로 + `modules/hf_compat.py`, 관리자에게 pydantic-settings · alembic · Mako 요청 → bge-reranker-v2-m3 받기(**12/3 끝**) → GPU 점검 → 데이터셋 등록 → 시험 학습 1 에폭 · 시드 1개 → 본 학습 → 9 변환 · 검증 평가 → 10 8001 · 시험 서빙). 코드는 모두 dev에 있음. **학과 서버 복구 대기(12/1)**
  - [x] 6-3. fp16 변환 · 검증셋 평가 코드(11/30, 브랜치 `feature/export-eval`, Claude)
    - `modules/export`: `export_fp16`(fp32 체크포인트 → `.half()` → `{DATA_ROOT}/exports/{export-NNNN}/model.safetensors` + 토크나이저), `measure_latency`(질문 1 + 후보 20, 예열 5, 50회, nearest-rank p95, GPU만), sha256, `export_meta.json`
    - `modules/evaluate.evaluate_validation`: 검증셋을 fp32 · fp16으로 채점 → 질문 단위 AUC(후보 최고 로짓 → 시그모이드) 둘, 하락 = fp32 − fp16(≤ 0.01이면 `precision_ok`), **τ는 fp16 확률로** `select_threshold(max_fpr=0.04)`, 검증 FPR · TPR, `roc_points`(임계값 반올림 안 함)
    - 공용 채점기 `modules/inference/torch_scorer.py`(평가 · 지연 · 추론 서버가 같이 씀)
    - API: 7.4.15 `POST /export-jobs`(끝난 학습 작업만, 아니면 613) · 7.4.12 `POST /evaluations`(export 대상만, `model_version`은 600, **검증셋만 → `test_set_version` null, design-changes 15번**, 등록은 시험셋 평가가 있어야) · 7.4.13 `GET /evaluations/{id}`(실패면 607, 시험셋 지표 · 베이스라인 칸은 null)
    - 작업 실행기: `on_create`(작업 행과 같은 트랜잭션에서 `reg_evaluations` 행) · finalizer(SUCCEEDED 결과를 API 프로세스가 `reg_evaluations`로 옮김, 실패하면 FAILED) → Codex C2의 평가 부분 해결
    - 마이그레이션 `c3a91e5f0b27`: `reg_evaluations.test_set_version` null 허용
    - torch 부분(`export/torch_backend.py` · `torch_scorer.py`)은 CI에서 시험 안 됨 → 11/30 노트북 GPU에서 확인(아래 6-4)
    - 남은 것(시험셋 나온 뒤, C): 시험셋 지표 + 95% CI, 베이스라인 3종, 7.4.14 비교, 7.4.16 등록, `auto_pipeline=true`, 추론 서버(:8001)
  - [x] 6-5. 모델 조회 · 메모 · 삭제(7.4.17~20) · 서빙 설정 조회(7.4.21) (12/3, 브랜치 `feature/models-deployment-read`, Claude) — 시험셋 없이 되는 부분을 먼저(backend SYNC가 7.4.17 · 7.4.21을 1시간마다 부르는데 600이었다)
    - 7.4.17: `status` 없으면 DELETED까지 전부(서비스 SYNC가 목록에 없는 버전을 DELETED로 바꿈), 최신순. 지표는 등록 manifest.metrics → 없으면 그 평가 metrics. `serving`은 마지막 reg_deployments가 CUSTOM이고 같은 버전일 때
    - 7.4.18: manifest(+model_version) · roc_points · baselines는 평가에서, train_curve는 model_version이 같은 학습 작업 → 없으면 평가 대상 export 작업 result의 train_job_id
    - 7.4.19: 메모만(500자, 넘으면 603). 7.4.20: 마지막 서빙 설정의 serving_version · previous_version은 610, 이미 DELETED면 그대로 200, 레지스트리를 DELETED로 커밋한 뒤 `DATA_ROOT/models` 안 패키지 폴더만 지움(밖이면 안 지움, `package_removed`)
    - 7.4.21: 정식 배포 행이 있으면 그 행 그대로, 없으면 시험 서빙 또는 LLM_ONLY(τ_LLM · 모델 ID · 프롬프트 null, design-changes 16번에 적음)
    - 공용 `app.serving.latest_deployment` 추가. 시험 `trainer/tests/test_models_api.py`(10개)
    - 7.4.16 등록 · 7.4.22 전환 · 7.4.23 롤백은 여전히 600(시험셋 · 등록 모델 필요)
  - [x] 6-4. 노트북 GPU로 torch 코드 확인(11/30, 브랜치 `feature/torch-gpu-check`, Claude): `trainer/tests/test_torch_gpu.py`
    - 환경: RTX 4050 Laptop 6GB, Python 3.9 + torch 2.1.2+cu121 + transformers 4.46.3 + numpy 1.26.4(서버와 같은 조합). 가상환경은 레포 밖 임시 폴더(SQLAlchemy의 greenlet은 3.9용 바이너리가 있는 `<3.2`)
    - 모델은 내려받지 않고 작은 XLM-RoBERTa(무작위, 단어 단위 토크나이저)를 테스트가 직접 만듦 → API로 학습(fp16 autocast · GradScaler, 2에폭) → fp16 변환 · 지연 p95 → 검증셋 평가까지 실제 작업 프로세스로 통과. 체크포인트 fp32 · 변환본 fp16 저장, fp32 · fp16 점수 차 < 0.05, 600단어 근거 자르기 확인
    - CUDA 없는 곳(CI · 로컬 기본 venv)에서는 건너뜀. 학과 서버에서도 `pytest trainer/tests/test_torch_gpu.py`로 같은 확인 가능
    - 확인 못 한 것: bge-reranker-v2-m3 실제 메모리 · 속도, 서버 `.pylib` 설치 경로
  - 시험셋 없는 데이터셋(`test_set_version` null)은 `auto_pipeline=false` 학습만 받고, 자동 연결 학습 · 평가 · 등록은 거부(design-changes 9번). 거부 오류 코드는 8.4에서 고른다
  - τ_LLM 측정 · 베이스라인 ③은 Sonnet **배치 API**로(검증 480 + 시험 약 300 ≈ $5 추정). 서비스 LLM_ONLY와 같은 모델 · 프롬프트 · 설정이어야 함. 키는 `easyq-ai`를 학과 서버 `.env`에만(서비스 키와 분리)
  - Codex 검토(11/27)에서 나온 것:
    - (12/1 정리) A5 · C2 나머지는 `auto_pipeline` · 등록 · 배포를 만들 때(시험셋 뒤) 같이, A6 고침(12/1, 번호가 겹치면 SAVEPOINT 안에서 다음 번호로 다시, `test_fault.py`), A10 해결(검증 표본에 답변 · 이관 둘 다 없으면 ValueError → 평가 작업 FAILED 607), A3 해결(5-A GPU 파일 잠금), C10 정함(6-1, 접수만). A4는 안 고침(고려): worker는 예외 종류 + 앞 300자만 남기고 전체 traceback은 서버 `worker.log`에만 — 바꾸려면 메시지를 우리가 쓴 문구로만 제한
    - A5 자동 파이프라인의 변환 · 평가 단계 실패도 606으로 기록됨 → worker가 실패 단계를 보고, runner가 604 · 606 · 607 고르기
    - A6 fault_id가 `count + 1`이라 동시 기록 시 겹칠 수 있음, DB 커밋 뒤 파일 쓰기 실패 시 불일치 → 충돌 재시도 · 호출자가 트랜잭션 관리
    - C2 작업 결과를 reg_models · reg_evaluations · reg_deployments · reg_test_sets에 반영할 API 쪽 마무리 처리(멱등) 만들기
    - A10 평가 표본이 비면 임계값 계산 예외 → 검증 후 607
    - A4(보안) 예외 메시지 · traceback에 질문 · 근거 · AI Hub 내용이 남지 않게: 핸들러는 정해진 메시지만, 로그 값 가리기
    - A3 작업 띄운 직후 pid 쓰기 전에 API가 죽으면 GPU 작업 두 개 가능(드묾) → C1 파일 잠금으로 함께 해결
    - C10 취소 응답 계약(7.4.9 CANCELLED까지 기다림 vs 접수만) 정하기
- [~] 7. 백엔드 연동: EC2 → SSH 터널 → 판정 호출, 시간 초과 대체 (최의찬 + 조현준 + Claude) — 6 · 조현준 합의 필요
- 나중(Should, v1.0 이후): 교안 멀티모달 rc-v2 (아래 "나중에")
- 알려진 사소한 문제(고치지 않음): D1 같은 생성 시각끼리 버전 문자열 정렬(`ds-v10` < `ds-v9`) — 시각이 같을 일이 사실상 없고 고치려면 마이그레이션 필요

```
지금 동시에: A · 3a · 4
A-3 검수(엄윤종) → 엄윤종 최종 데이터셋 ┐  
3a → 3b                                      ├→ 6 → 7
4 → 5 (+ 5-1)                                ┘
```

### 엄윤종에게 받을 것
| 받을 것 | 받아서 할 일 | 상태 |
|---|---|---|
| slides-v4 청킹 코드 | A 비교 | push됨(`origin/feature/dataset`, dev PR 없음 → PR 요청) |
| es-vN 파일 형식 | 3b | `build_eval_slides.py` → `eval_reference_chunks.jsonl`(lecture_id · source_key · page_no · chunk_index · text) + `meta.json` |
| 어려운 오답 · 재확인 라벨 | 학습셋 반영 | 어려운 오답은 rc-v1 2,100건 그대로(11/27) · 재확인 라벨 대기 |
| 데이터 구축 스크립트 | 리뷰 | PR #12 열림(11/27). AI Hub 다운로드 · 가공을 본인 PC에서 함(설계 3.1.3과 다름, design-changes 5번) · 결정 기록 `docs/notes/AIHub_다운로드_정리.md`가 레포에 없음 → 올려 달라고 요청 |
| 최종 train · validation · test.jsonl | 서버 `/home/t26112/easyq-data/upload/<폴더>/`에 두면 7.4.2 등록 → 6 | train 11/27 저녁 목표 · validation은 480 검수 뒤 · test 시작 전 |
| 시험셋 자체 녹음 강의 | 시험셋 포함 | 대기 |

### 단계 3 작업 설명 (Codex)
> 설계 원문: `docs/design/ch07_api.md` 7.4 머리말 표(공통 규칙) · 각 절, `ch06_process.md` 6.4.1 · 6.4.2, `ch03_data.md` 3.3.3(필드). 이 설명에 없는 설계 결정이 필요하면 구현하지 말고 "질문"에 적고 멈춘다.

**쓸 것 (이미 있음, 고치지 말 것)**
- DB: `from app.db import get_session`(FastAPI `Depends(get_session)`), 모델 `app.db.models`(RegDataset · RegTestSet · RegJob · RegFault · RegDeployment). 테이블을 바꿔야 하면 멈추고 질문.
- 작업: `from app.jobs.runner import get_runner` → `get_runner().gpu_job(session)`(GPU 작업 job_id 또는 None). 작업 제출 · 중단 API(7.4.6~9 등)는 이번 범위 아님.
- 오류: `raise TrainerError(Code.NOT_FOUND, ...)` 등, 성공은 `ok(data)`. 응답 형식 `{result_code, result_msg, data}`.
- 담당이 Claude인 `app/db/*` · `migrations/*` · `app/jobs/*` · `modules/fault/*`, 그리고 `app/main.py`는 건드리지 않는다.

**공통**
- 시각은 ISO 8601 **+09:00**로 내보낸다(DB는 UTC). `app/core/timefmt.py`에 `to_kst_iso(dt) -> Optional[str]` 하나 만들어 모든 API가 쓴다.
- 목록 API의 `page` · `size`: 설계서에 기본값이 없어 **page=1부터, size 기본 20 · 최대 100**으로 한다. 응답에 `total_count`.
- 없는 항목은 613. 목록 필터 · 쪽 번호 등 입력 오류는 603(11/27 변경, design-changes 6번). 601은 데이터셋 등록 · 병합 본문만.

**3a. 조회 API (먼저, 작은 PR 하나)**
| API | 구현 |
|---|---|
| 7.4.1 GET /health | `mode` · `serving_version` · `threshold`: reg_deployments에서 `deployment_seq` 가장 큰 행. 행이 없으면 LLM_ONLY · null · null. `gpu_busy`: `gpu_job(session) is not None`. `status`: 항상 `ok`, 적재 여부는 `model_loaded`(11/27, design-changes 3번. 지금은 `serving_state().loaded`, 5단계에서 8001에 묻도록 바꿈). worker가 10초마다 부르므로 DB가 비어 있어도 200이어야 한다 |
| 7.4.3 GET /datasets | reg_datasets 최신순(created_at desc). 항목 필드는 7.4.3 그대로, `test_use_count`는 reg_test_sets에서 |
| 7.4.4 GET /datasets/{v} | 7.4.4 필드 그대로. 없으면 613 |
| 7.4.24 GET /jobs | `type` · `status` 필터(값은 `JOB_TYPES` · `JOB_STATUSES`), 최신순. 항목: job_id · type · status · progress · created_at · finished_at |
| 7.4.25 GET /jobs/{id} | type · status · progress · stage · hold_reason · result · fault_id. 없으면 613 |
| 7.4.27 GET /faults | `from` · `to`(ISO 8601) · `code` · `job_id` 필터, 최신순 |

테스트: 임시 SQLite에 `alembic upgrade head` 후 `app.dependency_overrides[get_session]`로 바꿔 끼운다(`trainer/tests/test_registry_db.py` · `test_job_runner.py`의 fixture 참고). X-API-Key 헤더는 conftest의 `test-key`. 빈 DB · 행 있음 · 필터 · 613 · +09:00 형식을 확인.

**3b. 7.4.2 데이터셋 등록 (3a 머지 뒤)**
- `modules/dataset.validate_dataset(source_dir)`에 6.4.1 검사: 3.3.3 필드, 검증 · 시험 후보 ≤ 20 · 정답 근거가 후보 안, 강좌가 두 분할에 겹치지 않음, 검증 · 시험에 AI Hub 행 없음, 시험셋은 사람 라벨만. 어긋나면 601 + `errors`(파일 · 행 번호 · 사유, **행 내용은 넣지 않음**) + `record_fault(601, "dataset", None, 요약)`.
- `source_dir`는 `{DATA_ROOT}/upload/` 아래만 받는다(`..`나 밖 경로는 601). 통과하면 `{DATA_ROOT}/datasets/ds-vN/`로 복사하고 reg_datasets에 등록. 검증 · 시험셋 내용이 이전 버전과 같으면 val/test 버전을 이어 쓰고, 다르면 새 번호(내용 해시로 비교).
- `reg_datasets.status`는 값 목록이 아직 없다(질문 1번). **임시로 `READY`** 를 넣고 코드에 TODO를 남긴다.
- 평가용 교안 조각(es-vN, reg_eval_slide_chunks): 엄윤종 `scripts/data/build_eval_slides.py`가 만드는 `eval_reference_chunks.jsonl`(lecture_id · source_key · page_no · chunk_index · text)을 `source_dir`에서 읽어 저장한다. 파일이 이 형식과 다르면 멈추고 질문.
- 테스트 데이터는 테스트 안에서 만든 가짜 JSONL만 쓴다. `data/` 아래 실제 파일 · AI Hub 파일은 열지 않는다.

**끝 기준**: `uv run ruff check .` · `uv run pytest` 통과, Python 3.9 문법, `test_routes.py`의 28개 경로 그대로, PROGRESS 단계 3에 체크와 메모.

## 끝난 작업: 검색 모듈(retrieval, rc-v1) — PR #5 · #6 머지
- 같은 강의 안 벡터 20(gemini-embedding-2, 768) + Kiwi BM25 20 → RRF(k=60) 상위 20. 교안 slides-v4 규칙 청킹, 발화 30초 청킹.
- `scripts/search/`: 검증 후보 20 · 어려운 오답(이웃 제외, 최대 3). 실행은 `uv run --env-file .env ... --embedder gemini`.
- Gemini 실행 결과(11/26, `data/interim/search/rc-v1/`, 엄윤종 전달용 zip 있음): 검증 480 × 20, synth 근거 포함률 98.8%(상위 5 90.8%), 오답 2100(발화 1719 · 교안 381), 정답 근거 포함률 97.7%.
- 남은 것: 엄윤종 slides-v4 코드 받으면 `chunk_slides` 결과 비교, 실제 bge 토크나이저로 청킹 실행.

## 질문 (답이 필요한 것)
- ~~`reg_datasets.status` 값 목록~~ → 11/27 READY · ARCHIVED로 정함(3b C6).
- 팀 합의: 레지스트리 DB SQLite, 판정 모델 적재는 임대 방식(백엔드 v1.4 제안 수락, 워커가 1분마다 keepalive). `docs/work/design-changes.md` 참고.
- 백엔드 Q8 키워드 색인: 백엔드가 PostgreSQL `tsvector`를 쓰면 rc-v1(Kiwi BM25)과 검색 결과가 달라 rc-v1이라 기록하면 안 된다. 백엔드가 `retrieval` 패키지의 Kiwi BM25를 쓰도록 제안 → 팀 합의 필요.
- AI Hub(design-changes 5번, 엄윤종 회신 11/27 반영): 5-1 본인 PC에서 다운로드 · 가공(이유: 스크립트가 3.12 전용) 기록 끝, 결정 기록 문서는 PR #12에 추가됨. 5-2 팀 공용 계정 보관 — 전제 확인 대기: ① 서버의 AI Hub 데이터셋마다 최의찬 · 엄윤종 둘 다 승인 ② t26112 접속 정보는 두 사람만 ③ 데이터셋별 약관에 공동 이용 제한 없음.
  - **`/home/t26112/easyq-data/upload/ds-draft-5-inputs` · `ds-draft-5`에 AI Hub 파일 있음 → 에이전트는 열기 · 복사 · 내려받기 금지**(서버 VS Code 확장 포함).
- 서버 관리자(11/26 문의): 로컬 API 상시 실행, SQLite 파일, 강연 중 GPU 0번 사용 — **모두 가능 답변(최의찬 기억, 원문 미확인, 12/3 기록)**. (`/data` 없음 → `DATA_ROOT=/home/t26112/easyq-data`로 확정, design-changes 4번)

## 다음 할 일
- **12/16 배포 상태 (서비스 · 학과 서버 모두 반영, 실강연 확인 끝)**
  - 학과 서버: dev 351c909로 8000 재시작, judge-v1 운영 τ 0.877 → **0.5**(12/15 20:32 KST, 설계 변경 22). 8001 그대로
  - EC2: 백엔드 main c7623dc 배포(12/16 00:06 KST). 설계 변경 22~28 전부 반영(변환 글 · 답변 v4 · 쪽 번호 · 청중 넘기기 · 화면 근거 · 제목 경로).
    프론트 main a119435(`[n]` 숨김 · 부족해요 → 넘기기 창). 실강연에서 목차 · 문제정의 · 이 코드 질문 답변, 숫자 숨김 · 넘기기 창 확인
  - **설계 변경 28(제목으로 가리키는 질문)**: AI #41 · #42, retrieval-v0.5.0 · v0.5.1, 백엔드 #32~#35. 판정이 점수 미달로 이관할 때만
    쪽 첫 조각 앞 3줄의 제목과 정확히 같은지 보고 그 쪽으로 답한다(같은 교안의 붙은 두 쪽까지). route `TITLE_REFERENCE`, 관리자 지표에 추가
  - 판정 모델 지표 재계산(시험 A, 변환 글, 모델 단독): τ 0.877 AUC 0.927 · 오답 즉답 1.9% · TPR 54.7%,
    **τ 0.5 오답 즉답 14.5%(61/422, 11.4~18.1%) · TPR 84.9%** → 모델 단독은 목표 5% 미달, 서비스는 Sonnet 2차 확인으로 거름
  - **남은 일**: 시험 A 강연 교안 다시 올리기 → 시험 A 서비스 재실행(약 $4~5 + 채점) → PPT 23 · 24 함께 갱신(23은 τ 0.5 기준) → 대본.
    오답 즉답률 5% 목표의 적용 대상을 서비스 전체로 옮길지 결정 필요(정하면 design-changes 22에 덧붙임). AI 레포 dev → main PR(사용자: 나중에)
- **12/15 교안 설명 문장 변환 · 운영 τ 0.5 (design-changes 22번)** — AI `feature/judge-input-conversion`, 백엔드 `feature/slide-sentences`
  - 원인: 12/14 시연 강연에서 질문 전부 이관. 판정 모델(MIT 발화 문장으로 학습)이 글머리표 슬라이드 글에 낮은 점수
  - AI 레포: 7.4.22 `threshold` 입력(서빙 중인 등록 버전의 τ만 바꾼 배포 행, 사유 필수, 0 초과 1 미만). 전체 시험 통과, Codex 검토 반영
  - 백엔드: 교안 처리 때 조각마다 Haiku가 설명 문장 → `knowledge_chunks.judge_content`. 검색 · 판정은 변환 글, 답변 · 인용 · 요약은 원문. api_usage operation `DOCUMENT_TEXT`(단가 `DOCUMENT_TEXT_INPUT/OUTPUT_USD_PER_MTOK`). 백엔드 팀에 컬럼 추가(+ operation 제약 있으면 값 추가) 요청함. 스키마 파일이 없어 백엔드 시험은 컬럼 추가 뒤
  - 측정(시험 A, 로컬): τ 0.5 + 변환 + v3 → 처리율 79.9%, 라벨 기준 오답 7.3%(Haiku로 다시 보면 "답 못 함" 0/31), 의견 이관 98.1%, 발표 교안 질문 10/11. 근거 충실도(인용 조각만) 93.8% · 문맥 포함 97.6%
  - **근거 충실도는 측정마다 흔들림**: τ 0.877 + v3를 두 번 따로 생성하면 94.7% · 96.9%(같은 답 16/101). 같은 질문끼리 τ 0.877 94.6% vs τ 0.5 94.3%, 새로 답한 51개 92.9%. 발표에는 단일값 96.9% 대신 평균 · 범위로
  - 사람 확인 엑셀: `data/local/answer-cmp/사람확인_라벨상오답_tau05.xlsx`(31건, 팀 안에서만)
  - 남은 일: 두 PR 머지 → 백엔드 배포 → 학과 서버에서 `PUT /api/v1/deployment {"model_version":"judge-v1","threshold":0.5,"reason":...}` → 기존 교안 다시 올리기 → 서비스에서 시험 A · 지연 다시 재기
  - 12/15 추가: 답변 v3(설계 변경 23번, AI #34 · retrieval-v0.3.0 · 백엔드 #26), 페이지 지목 질문(24번, 백엔드 #27 · AI #36). 배포는 이것까지 끝내고 한 번에
  - 12/15 청중이 "부족해요"와 함께 강연자에게 넘기기(설계 변경 26번): 백엔드 #29 · 프론트 #93 · AI #39 머지. 남음: 스키마 CHECK에 AUDIENCE_REQUESTED(백엔드 팀에 요청)
  - 12/15 "이 코드"처럼 가리키는 질문은 질문할 때 화면으로(설계 변경 27번): retrieval `reference` · answer-v4(AI `feature/on-screen-evidence`),
    백엔드 `feature/on-screen-slide`(최근 발화 투표로 지금 슬라이드 → 후보 앞에 추가, 판정 τ는 그대로). retrieval 새 태그 · worker 핀 필요.
    프롬프트 규칙("흐릿하면 이관") 실험 4회(시험 A 210 · 검증 80, 약 $2.5)는 5건 중 0~1건만 잡아 채택 안 함(v4 규칙안은 로컬 브랜치 `feature/answer-v4`에만).
    시험 A에 질문 시각이 없어 오프라인 측정 불가 → 배포 뒤 발표 교안으로 "이 코드 …" 질문 확인
  - 12/15 교안 그림 · 차트 → 글(설계 변경 25번, 백엔드 `feature/slide-figures`): PDF 렌더 · PPTX 이미지를 Haiku가 설명, PPTX 차트는 XML에서 값 직접.
    학과 서버 판정 비교(발표 교안, 후보 20개 고정, 서비스와 같은 변환): 그림 질문 14개 중 정답 쪽 1위 7 → 13, 1위 · τ 0.5 이상 5 → 13,
    τ 0.877 이상 1 → 8. 일반 질문 11개는 1위 11 → 11, τ 0.5 이상 9 → 10(나빠진 것 없음). 남은 실패: "시연에서 전달된 질문"(p23에 밀림, 0.608).
    검색(임베딩) 순위 변화는 이 비교에 없음 → 배포 뒤 서비스에서 다시 잰다. 비용: 설명 약 $0.004 · 변환 약 $0.01(27장)
  - 나중에: 교안 근거 과잉 해석(이유 · 목적 덧붙임) 막는 프롬프트 한 줄(PR #34 쪽, 2회 측정 필요 약 $1.3), "N페이지" · 목차 질문(페이지 인식 검색), 교안 재처리 때 변환 결과 재사용
- **12/14 답변 프롬프트 v2 · v3(근거 충실도 76.9% → 95%)** — 브랜치 `feature/answer-prompt-v2`(Claude)
  - 원인(엄윤종 9.1 측정): 서비스가 인용 조각 앞뒤 300자를 같이 주는데 인용은 가운데 조각만 → 문맥 내용이 "근거 없음". 문맥 포함 97.5%
  - [x] `retrieval.prompts` answer-v1(백엔드 qa.py ANSWER_SYSTEM · 입력 형식 그대로) · answer-v2(사용자와 확정: 사실은 `<evidence>` 본문만 · 충분 기준 · 문장마다 인용 · 해요체 · STT는 교안 표기만 · 핵심이 빠지면 INSUFFICIENT), `get_answer_prompt`, retrieval 0.3.0. 프롬프트 전체 정리: `docs/work/prompts-current-1214.md`(main 작업 폴더, 커밋 안 함)
  - [x] `scripts/eval/answer_compare.py` prepare · submit · collect: 같은 질문 · 같은 근거(정답 근거 + 검색 순위로 5개, 앞뒤 300자)로 버전별 Sonnet 배치 → 서비스와 같은 후처리 → 엄윤종 `faithfulness.py` 입력(results.jsonl · 근거 파일). 채점 스크립트 dry-run으로 근거 120/120 찾음
  - [x] 검증셋 30개(정답 근거 있는 ANSWERABLE, 시드 42) — 근거 충실도(인용 조각만, faithfulness.py): **v1 89.1% · v2 90.7% · v3 95.0%**(문맥 포함 96.5 · 97.5 · 97.1), 답변 비율 96.7 · 100 · 96.7%. 비용 합계 약 $0.7
    - v2(문맥은 읽기만)로는 문맥 내용이 계속 섞임(근거 없음 14개 중 11개가 문맥) → **answer-v3**: 앞뒤 조각 300자를 번호 붙은 근거로 넘겨 인용 가능(`expand_with_neighbors`). 근거 없음 16 → 7개, 인용 50개 중 8개가 앞뒤 조각. 측정 기준은 그대로
    - v2 첫 실행은 인용을 마침표 뒤에 붙여("~예요. [1]") 서비스 문장 자르기와 어긋남 → 마침표 앞으로 고침
  - [x] **시험 A(엄윤종 12-09 측정 파일, 서비스가 실제로 넘긴 근거 그대로)**: 답변 생성까지 간 101개(AI 답변 99 + 답변 단계 이관 2), 답변 가능 94개 기준 근거 충실도 **v1 75.6% → v3 96.9%**(근거 없는 주장 123 → 9개, 문맥 포함 98.5 · 98.9%), 답변 비율 둘 다 99/101. v1 재생성이 서비스 기준선 76.9%와 거의 같아 재현 확인. 비용 합계 약 $1.9
  - [x] Codex 검토(12/14) 반영: 서비스 조각 매핑 키가 겹치면 멈춤 · v1이 답한 것만 고르던 표본을 답변 단계 이관까지 넓힘 · 고른 조각 사이 조각의 앞뒤 문맥 양쪽 다 넣음. 고려할 것: 교안 이웃을 같은 문서 · READY 조각으로 한정(서비스 qa.py) — 시험 A는 강의당 교안 하나라 영향 없음. 검증 30개 v3(95.0%)는 고치기 전 코드
  - [x] **설계 변경 23번으로 결정(12/15, 최의찬: 허용)**: v3는 답변에 넘기는 근거가 5개를 넘고(평균 11.6개, 앞뒤 조각 포함) 앞뒤 조각도 `answer_citations`가 될 수 있음 → 백엔드 qa.py가 `get_answer_prompt("answer-v3")` · 앞뒤 조각 인용 저장(백엔드 PR) → 서비스 재측정으로 9.1 공식 수치
  - 화면의 `[1]` 표시: 프론트에서 지우기로(브랜치 `fix/hide-citation-numbers`, 프론트 레포 쓰기 권한 없어 push 못 함)
- **12/3 학과 서버 학습 준비** — 브랜치 `feature/hf-compat-server`(PR 전)
  - 결정(최의찬): 학과 서버에 패키지를 직접 설치하지 않는다(`pip --target .pylib`도 안 함, 가이드: 가상환경 금지 · 관리자 요청). 서버 관리자 11/26 답변: 로컬 API 상시 실행 · SQLite 파일 · 강연 중 GPU 0번 모두 가능(최의찬 기억, 원문 미확인)
  - 서버 패키지(가이드 pip list + 12/3 확인): fastapi 0.110.1 · pydantic 2.6.4 · SQLAlchemy 2.0.29 · uvicorn 0.29.0 · torch 2.1.2 · numpy 1.26.2 · transformers 4.57.2 · tokenizers 0.22.1 · safetensors 0.4.3 · hub 0.36.0. **없음: pydantic-settings · alembic · Mako** → 12/3 관리자(전준혁)에게 2.2.1 · 1.14.1 · 1.3.12 요청(신규만, 기존 변경 없음). alembic 1.15+는 typing-extensions ≥4.12라 서버(4.9.0)와 안 맞아 1.14.1
  - transformers 4.57.2는 torch 2.1에서 import 실패(`register_pytree_node`) + 4.57.2 토크나이저 버그(어휘 10만+ 로컬 폴더 → `'dict' object has no attribute 'model_type'`). `modules/hf_compat.py`가 둘 다 맞춤(torch 2.2+ · 다른 버전에서는 아무것도 안 함). transformers는 이 모듈을 거쳐서만 가져온다
  - 확인: 서버 GPU 0번에서 실제 bge로 불러오기 · 학습 1스텝 · fp16(점수 차 0.04) · 지연 p95 8.3 ms · 최대 11.9 GB(`_srv/srv-bge.sh`). 노트북에서 서버 버전 그대로(Python 3.9) 전체 시험 230개 통과(GPU 시험 포함). 서버에 TensorFlow가 있어 `USE_TF=0`
  - 고친 것: `test_torch_gpu.py`가 공용 임시 DATA_ROOT를 써서 전체 묶음으로 돌리면 `exports/export-0001`이 겹쳐 실패 → 시험마다 DATA_ROOT 분리
  - Codex 검토(12/3) 반영: GPU 0번만 쓰도록 server-train 문구 수정, design-changes 1번의 `pip --user`를 직접 설치 안 함으로, pyproject 최소 버전보다 낮은 서버 버전은 예외로 문서화, 우회 토크나이저 저장 → 다시 읽기 시험 추가. 실제 bge 토크나이저 비교도 끝(12/3 서버, `_srv/srv-tokcmp.sh`): 우회 토크나이저 == XLMRobertaTokenizerFast(특수 토큰 · 패딩/자르기 방향 · 최대 길이 · 쌍/단일 입력 · decode, 저장 뒤 다시 읽기까지 같음). config.json 없는 폴더를 4.57.2로 읽으면 'incorrect regex pattern'(mistral) 경고가 뜨지만 토큰은 같다(무시)
  - **12/4 서버 준비 끝**: 관리자 설치 확인(pydantic-settings 2.2.1 · alembic 1.14.1 · Mako 1.3.12, 기존 패키지 변경 없음). 서버 코드 dev `22e34cd` 받음, `.env`(600, prod, 키는 서버에서 생성 · 미출력) · `easyq-env.sh` 만듦. alembic head `a7d4e2c9b1f0` → `registry.db` 생성. API 127.0.0.1:8000 켬(pid `easyq-data/api.pid`, 로그 `easyq-data/logs/api.log`) — 키 없이 401, 키 넣고 200(LLM_ONLY). 스크립트는 `_srv/srv2.sh` · `srv3.sh`(git 제외)
  - **12/4 데이터셋 등록 끝**: 기본 학습 설정 base_model = 서버 bge 폴더(7.4.11). `upload/ds-draft-6` → **ds-v1**(script_version `make_upload@ds-draft-6`, rc-v1, val-v1 · es-v1, 시험셋 없음, contains_aihub=true). train 질문 2,996 · 쌍 4,257(ANSWERABLE 1,196 · INSUFFICIENT 1,204 · OPINION 596 / OCW 1,996 · SQuAD 500 · AI Hub 500), validation 475(정답 후보 포함률 0.987). build_info.json의 pending(공개 데이터 null 거부)은 design-changes 13번으로 이미 해결 → 엄윤종에게 알림 필요. 스크립트 `_srv/srv4.sh` · `srv5.sh`
  - **12/4 시험 학습 끝(train-0001, `_srv/srv6.sh`)**: GPU 0번 비어 있음 확인 뒤 ds-v1 · 1 에폭 · 시드 42. **SUCCEEDED, 약 2분**(10:53:54 → 10:55:46, 적재 · 검증 포함). GPU0 최대 약 22.2 GB/24.5 GB(nvidia-smi 30초 간격, PyTorch 캐시 포함), 끝나고 42 MiB로 반납. pos_weight 2.398, train_loss 0.592 · valid_loss 0.387 · **valid_auc 0.943**. 체크포인트 2.2 GB(fp32)
  - **12/4 본 학습 끝(train-0002, `_srv/srv7.sh`)**: ds-v1 기본 설정(3 에폭 · 시드 42/43/44, patience 1). **SUCCEEDED, 약 13분**(10:59:00 → 11:11:43). GPU0 최대 약 23.3 GB, 끝나고 반납. 시드별 최고 valid_auc 42: 0.9431(3 에폭) · 43: 0.9467(1) · **44: 0.9489(1, 채택)**, 평균 0.9462 ± 0.0029. 2 에폭부터 valid_loss가 오르고 train_loss가 빠르게 내려가 과적합 경향(43 · 44는 2 에폭에서 조기 종료). 체크포인트 `checkpoints/train-0002/checkpoint` 2.2 GB
  - **12/4 fp16 변환 · 검증 평가 끝(`_srv/srv8.sh`)**: export-0001(train-0002 → fp16, 1.1 GB, 약 30초, latency_p95 **99 ms**, 기준 4.4 ≤ 500 ms · 서비스 대체 800 ms). eval-0001(검증셋만, 약 2분): valid_auc fp32 0.94892 · fp16 0.94891(하락 0.00001), **τ 0.8771**(FPR 4% 이하 중 TPR 최대), **valid_tpr 0.615**(목표 ≥ 0.5) · 오답 즉답률 0.0379, 대상 답변 가능 156 · 이관 317, ROC 점 461개. 시험셋 지표 · 베이스라인은 시험셋 뒤
  - **12/4 판정 추론 · 시험 서빙 켬(`_srv/srv9.sh`)**: 8001 127.0.0.1(pid `easyq-data/inference.pid`, 로그 `logs/inference.log`, 키 없이 401). 시험 서빙 eval-0001 → `/health` mode CUSTOM · serving_version export-0001 · τ 0.8771. keepalive 뒤 약 5초 만에 적재, GPU0 약 1.4 GB. 지어낸 문장 판정: 후보 2개 23 ms(관련 0.997 / 무관 0.001 → ANSWER), 후보 20개(각 약 120단어) × 20회 **p50 35 ms · p95 36 ms**(8000 기준, 터널 제외), 모두 200. 8001 · 시험 서빙은 켜 둠(마지막 keepalive 5분 뒤 GPU에서 내림)
  - **12/4 백엔드 연결 시작(단계 7)**:
    - 학과 서버 로그로 확인: `POST /judgments`는 srv9 시험 21건뿐 → 백엔드 요청은 아직 학과 서버에 오지 않음. 백엔드 compose 기본값 `TRAINING_API_BASE_URL`이 `trainer-mock:9000`(τ 0.35)이라 `.env`에 안 넣으면 mock으로 판정됨
    - 확인 방법: 백엔드 `questions.decision_snapshot`의 `route`(CUSTOM · FALLBACK_LLM_ONLY + `fallback_reason` · FIXED_LLM_ONLY) · `model_version`(export-0001) · `threshold`(0.877) · `judge_ms`, 학과 서버 `grep -c 'POST /api/v1/judgments' ~/easyq-data/logs/api.log`가 21보다 느는지
    - 조현준 개발 PC 터널 키(`easyq-devpc`, SHA256:3XevruVt…Rqi0) 학과 서버 등록(`_srv/srv10.sh`): `restrict,port-forwarding,permitopen="127.0.0.1:8000",command="/bin/false"`, 줄 이름 `easyq-tunnel-devpc-backend`(회수 시 이 줄만 삭제). OpenSSH 8.7p1, authorized_keys는 이 한 줄. sshd 설정은 읽기 권한 없어 포워딩 허용 여부는 시험으로 확인
    - API 키는 최의찬이 조현준에게 개인 메시지로 전달
    - 다음: 조현준 PC에서 터널(→ /health 401) · `.env` 두 값 · 질문 1건 `route=CUSTOM` 확인, 터널 포함 judge_ms 800 ms 이내 확인 → EC2 배포 뒤 EC2용 키 새로 받아 교체(개발 PC 키 삭제), 학교 방화벽 22번 확인
    - 할 일: 학과 서버 비밀번호 변경(12/4 접속 기록에 실패 3회 — 오전 시간 초과 재시도로 보임), 노트북 터미널에 출력된 API 키 화면 지우기
  - **12/5 연동 확인 · 9장 평가 논의**:
    - 조현준 보고: 터널로 학과 서버 모델(export-0001, τ 0.877) CUSTOM 판정 117 · 121 ms. 터널 없을 때 `ERROR` → LLM_ONLY 확인. **611 → `MODEL_UNAVAILABLE` 대체는 미확인** → 시험 서빙을 잠깐 끄고 함께 확인(시간 조율 중)
    - 백엔드 요청(`AI팀_요청_설계유지항목_2026-12-04`, 12/5 회신 보냄): A1 es-v1 있음(6.0001 394조각, 시험셋 등록 때 es-v2) · A2 `ngram_hashes` · A3 묶음 재사용 함수 → **`retrieval` 0.3.0(우리)** · A4 7.4.22 · 23은 시험셋 뒤, 재전송 전 7.4.21 확인 · A5 611=MODEL_UNAVAILABLE / 600 · 603=ERROR / TIMEOUT 동의
    - 엄윤종 「9장 성능 평가 방안」 · 「평가용 교안 조각 추가」(12/5 회신 보냄): 9.2는 설계대로. 9.1은 6.172에 음성이 없어 서비스에 발화를 못 넣음 → 엄윤종 안(2~4 고정 후보 재현 · 1 교안만 강연) vs 우리 제안(시험용 DB에 발화 조각 직접 넣는 백엔드 스크립트, 조현준에게 가능 여부 문의) — **결정 대기**
    - es-draft-4(2,061)에 **한국어 6.172 조각 없음** → 추가 요청. 재현기는 답변 프롬프트를 `retrieval`(answer-v1)에서 불러 쓰게 제안. 비용 절감안: RAGAS 채점 Haiku 5.5 · 20개 시범 · 본 측정 1회(평가 전체 Claude 약 $10~12 추정). 실전 시범(팀원 강의 + 자연 질문 30~50개) 제안
    - **등록 검사 수정(12/5, design-changes 17)**: 시험 행은 `label_reviewer1`만 필수, `label_reviewer2`는 표본 행만(값이 있으면 형식 검사). 브랜치 `feature/test-reviewer2-optional`
    - **12/5 시험셋 등록 끝(엄윤종, 오류 0)**: `upload/ds-draft-8` → **ds-v2** · val-v1(재사용) · **test-v1** · **es-v2**. 시험 601(답변 가능 179 · 근거 부족 316 · 의견 106 → 이관 대상 422 ≥ 400, 의견 ≥ 100 충족. 6.172 597 · 자체 녹음 4), 검증 475 그대로. gold_in_candidates 검증 0.987 · 시험 0.994. 조각 2,261(6.0001 394 · 6.172 영어 1,630 · 한국어 200 · 자체 녹음 37). 조현준에게 조각 변경 알림. ds-v2 학습셋이 ds-v1과 같은지(한국어 교안 쌍 추가 여부) 확인 필요
    - **설계서 v1.1 AI 파트 정독(12/5)**: 고칠 곳 엄윤종에게 전달 — 8.4.3 611 HTTP 500 → 503, 표 10.2 계정(팀 계정 t26112) · OS(Rocky Linux), 7.4 예시 템플릿 값(ACTIVE · "0000…" · placeholder) · Type 칸, 해제 시점 표현. 설계는 있는데 코드에 없던 것: 실행 로그 `trainer-{date}.jsonl`(8.3), 평가 리포트 `evaluations/eval-NNNN.json`(7.4.29) → 6-6에서 같이
  - [~] **6-6. 시험셋 평가 · 베이스라인 · 등록 · 배포(12/5 시작, 브랜치 `feature/test-eval`, Claude)** — 목표 12/8~12/9
    - 7.4.12 시험셋 지표(τ 고정, ROC-AUC · 오답 즉답률 · TPR + 95% 구간, 라벨별 이관율, 질문 출처별, 쌍 단위 AUC, 검색 보조 지표) · 평가 리포트 파일 · 실행 로그
    - 베이스라인: ② PRETRAINED는 서버 GPU, ①③은 **로컬 점수 파일(design-changes 18, 12/5 결정)** → `baseline_scores_path`. ③ Sonnet 배치(약 $6)는 실행 전 승인
    - 7.4.16 등록(조건 · 시험셋 사용 횟수 · 패키지 · manifest) · 7.4.14 비교 · 7.4.22 전환(8001 적재 점검) · 7.4.23 롤백
    - [x] 코드(12/5): 639a2f6 시험셋 평가 · 리포트 파일 · 실행 로그 / 3ce40e6 베이스라인 · `scripts/eval/baseline_scores.py` / 5d6064a 등록 · 비교 · 전환 · 롤백 · `/internal/check`. pytest 372 통과
    - [x] Codex 검토(12/5) 반영: 등록에 max_fpr = 0.04 확인, 같은 변환본 재평가는 시험셋 사용 횟수 한 번 · 등록 한 번, ③ 재사용은 프롬프트 버전 · 모델 ID 일치 때만, 배포 점검은 keepalive 적재 · 다른 점검과 겹치면 609, 질문 번호 중복 검사, 전환 · 롤백 직렬화. 남긴 것(고려): 후보 0개 이관 대상은 평가에서 빠짐(검증셋과 같은 규칙, ds-v2는 해당 없음 추정)
    - [x] dev PR #25 머지(12/5, CI 통과)
    - [x] 12/7 학과 서버(`_srv/srv12.sh`): dev 5ec60c2 반영 · 8000 · 8001 재시작 → eval-0002(export-0001 × ds-v2, ②만). EC2 터널 키(`easyq-ec2-tunnel-2`, SHA256:hRj0LUqa…XA4yA) 등록(`_srv/srv13.sh`, 8000 포워딩 전용, 줄 이름 `easyq-tunnel-ec2-backend`). 개발 PC 키는 EC2 터널 확인 뒤 삭제
    - [x] 12/7 ①③ 점수(로컬, 승인): ds-v2 검증 475 · 시험 601 받음(AI Hub 0) → ① gemini-embedding-2 → ③ Sonnet 배치 `msgbatch_01MP5gYdf8SXuUAVg1q4sAzQ`(1,076건, 넘김 101) → `upload/baselines.json` → eval-0003(`_srv/srv14.sh`)
    - [x] 12/7 시험셋 결과(eval-0003, test-v1): ROC-AUC **0.930**(0.908~0.951) · 오답 즉답률 1.4%(0.7~3.1%) · TPR 0.534(0.460~0.606) · fp16 하락 0.00001 · p95 99 ms. 베이스라인 AUC ① 0.522 · ② 0.868 · ③ 0.920(TPR 0.258, 구간 겹침 → 보고서에는 같은 오답 즉답률에서 TPR 2배 · 속도 · 비용으로 설명). τ_LLM 95
    - [x] 12/7 등록(`_srv/srv15.sh`): **judge-v1**(eval-0003, test_use_count 1, deployable, sha256 f53c629a…). 시험 서빙(export-0001) 그대로
    - [x] 12/8 15:58 전환 점검(`_srv/srv16.sh`, 혼자): 전환 judge-v1(적재 점검 통과, τ_LLM 95 전달) → 판정 ANSWER 24 ms → 롤백 LLM_ONLY(keepalive loaded false, 판정 **611 · HTTP 503**) → 롤백 대상 judge-v1로 재서빙 → 판정 16 ms. 지금 judge-v1 CUSTOM. LLM_ONLY 구간은 약 1초라 백엔드 MODEL_UNAVAILABLE 대체는 따로 확인 필요. PR #26(7.4.6 재수집, 엄윤종, Claude 검토 · design-changes 20 승인)은 12/8 dev 머지, 서버 반영은 8000 재시작 필요(611 백엔드 확인 때 같이)
    - [~] 12/8 **7.4.7 auto_pipeline**(브랜치 `feature/auto-pipeline`, Claude): 학습 작업 프로세스 하나가 학습 → fp16 변환 → 평가를 이어서 하고(`modules/train/pipeline.py`, 변환 · 평가는 7.4.15 · 7.4.12와 같은 함수), 끝나면 API 프로세스의 `finalize_train`이 변환 · 평가 행 기록 → 등록 조건 확인(시험셋 사용 횟수 +1) → 등록(`register_evaluation`, 7.4.16과 공용) → 서빙 버전과 비교. fp16 하락 > 0.01 → HELD precision_drop(stage eval, 횟수 안 셈), 미달 → HELD below_target(stage register, `result.hold_failures`). 변환 · 평가 번호는 제출 때 정함(실행기 잠금 안, GPU 독점). 중간 실패 · 중단이어도 시작한 단계는 행을 남김(번호 겹침 방지), 장애 코드는 단계별(변환 604 · 평가 607). 베이스라인은 7.4.12 재사용 규칙 그대로 → ds-v2는 eval-0003의 ①②③ 재사용, 새 시험셋은 ①③이 없어 below_target(dc 18). ruff · pytest 407 통과(새 시험 6). Codex 검토(12/8) 반영: 평가 뒤 등록 전 중단 확인, 등록 끝난 작업은 마무리를 다시 불려도 그대로, 자동 평가 작업 result 형식을 7.4.12와 같게. 남긴 것(고려): 등록 중 `session.commit()`이 학습 작업 SUCCEEDED를 먼저 드러냄 → 패키지 복사 중 API가 죽으면 "성공 · 모델 없음"(그때는 7.4.16에 eval 번호로 직접 등록), 실패한 변환 · 평가 행에는 fault_id 없음(장애는 학습 작업에 하나). 남은 것: dev PR · 서버 반영(8000 재시작)
    - [x] 12/8 auto_pipeline dev 머지(PR #28) · 서버 반영(`_srv/srv17.sh`): dev 2ac4f7f(PR #26 · #28), 8000만 재시작, 재수집 API 603(입력 검사) · 학습 613 · 배포 judge-v1 CUSTOM 그대로 · 8001 그대로
    - [x] 12/8 **7.4.5 검수 라벨 병합**(브랜치 `feature/merge-labels`, Claude, design-changes 21번 결정): `merge_labels` · `mask_pii`(modules/dataset), `POST /datasets/{v}/reviewed-labels`. 2차 마스킹에서 새로 가린 게 있으면 행 제외(masked) → 평가용 교안 조각 · 검증 · 시험 후보 근거 · 질문과 5단어 묶음 80% 이상이면 제외(excluded_overlap, retrieval.overlap 규칙) → 중복 · 라벨 충돌 제외(skipped, 기준 학습셋에 이미 있는 쌍 포함) → evidence_id · course_id를 `fb-` 익명 ID로(요청 안에서 같은 강좌는 같은 ID, 대응표 미보관) → 기준 버전 복사 후 train.jsonl에만 더해 새 버전(검증 · 시험 · es 버전 그대로, parent = 기준). 더할 행이 없으면 새 버전 없이 기준 버전을 돌려줌. request_id 멱등(reg_merge_requests). 피드백 행은 lecture_id · question_type null. Codex 검토 반영(기준 학습셋 중복 제외, 폴더 이동 실패 시 병합 요청까지 되돌림, 다른 기준 버전에 같은 request_id면 603, 병합은 잠금으로 한 번에 하나). ruff · pytest 417 통과. dev 머지(PR #29) · 서버 반영(`_srv/srv18.sh`): dev 4128446, 8000만 재시작, 병합 API 613(없는 기준 버전, 레지스트리 무변경) · 배포 judge-v1 CUSTOM 그대로 · 8001 그대로. 실제 병합은 백엔드 API-55 호출 때 처음 돈다
    - [x] 12/8 21:07 **auto_pipeline 서버 한 바퀴**(`_srv/srv19.sh`): ds-v2 기본 설정 → train-0003 · export-0002 · eval-0004 → **judge-v2 등록**, 약 15분, SUCCEEDED, GPU0 최대 약 23.6 GB(8001 CUDA 초기화분 288 MiB 포함), 끝나고 338 MiB로 반납. 시험셋 ROC-AUC 0.929(0.906~0.949) · 오답 즉답률 2.1% · TPR 0.551 · τ 0.863 · fp16 하락 0.00002 · p95 100 ms. judge-v1과 비교 deployable false("roc_auc 0.92883 < base 0.930228") → 전환 안 함, judge-v1 CUSTOM 그대로. test-v1 사용 횟수 +1. 사전 점검에 우리 8001(inference.pid)은 GPU0 프로세스에서 빼도록 고침
    - [x] 12/8 모델 관리 서버 확인(`_srv/srv20.sh`, 진도표 T-15 · T-16): 7.4.17 목록(judge-v1 serving · judge-v2) · 7.4.18 judge-v2 상세(ROC 점 572 · 베이스라인 3종 · manifest) · 7.4.19 메모 수정 · 다시 읽기 모두 200, 서빙 버전 judge-v1 삭제 요청은 610으로 거부. judge-v2 삭제(7.4.20, 패키지 영구 삭제)는 관리자 화면 비교 확인 뒤 `bash -s -- delete`로
    - [x] 12/8 design-changes 19 결정: 7.4.14 자동 평가 없이 "먼저 평가" 유지(설계서는 제출본이라 그대로, 결과 보고서에 적음)
  - 남은 순서: 백엔드 연결 마무리(위) → τ_LLM · 답변 프롬프트 검증셋 측정(Sonnet 배치 약 $5, 승인 필요) → answer-v2 · llm-only-v2 제안(의견 질문 규칙 · "충분" 정의 · 그림 · 표만 가리키는 근거는 INSUFFICIENT) → 시험셋(엄윤종) 뒤 등록 · 배포
  - 지움(12/3, 최의찬 결정): `trainer/requirements-server.txt` · `requirements-gpu-server.txt`(.pylib 직접 설치용, 이제 안 씀)
- **12/1 기준 정리** — PR #16(변환 · 검증 평가) · #17(노트북 GPU 확인) · #18(추론 · keepalive · GPU 잠금) · #19(시험 서빙) dev 머지, `retrieval-v0.1.0` 태그 push. 브랜치 `feature/prep-v03`: LLM_ONLY 프롬프트 이전(retrieval 0.2.0) · 장애 번호 재시도(A6) · server-train.md 9 · 10번(변환 · 평가 · 8001 · 시험 서빙). PR은 사용자 승인 뒤.
  - Codex 검토(12/1) 반영: 프롬프트 문구 전체 비교 시험, GPU 시험에 `httpx` 설치 안내. 고려할 것(안 고침): 장애 번호 재시도를 두 세션 동시 실행으로는 시험하지 않음 · 충돌 뒤 번호 하나를 건너뛸 수 있음(번호 순서만 어긋남)
  - 지금 가능(사람): v0.3 점검(12/2) dev → main PR · 태그, `retrieval-v0.2.0` 태그 승인, 1-4 기록 · 재생용 강의 · 질문 고르기, 엄윤종 확인(ds-draft-6 업로드 · 6.172 시험셋 일정), 팀 합의 답변(SQLite · Q8 · AI Hub 5-2), [백엔드] 12/1 메시지 전송
  - 학과 서버 복구 뒤: 6-2(`server-train.md` 0~10) → 단계 7 백엔드 연동(터널 경유 800 ms · bge 메모리) → 노트북 torch 환경(약 5 GB) 삭제
  - 시험셋 뒤: 시험셋 지표 + 95% CI, 베이스라인 3종(τ_LLM 포함, Sonnet 배치), 7.4.14 비교 · 7.4.16 등록, 정식 배포 · 롤백, `auto_pipeline`
- (지난 기록) Claude: 단계 1 · 2 끝(PR #7 · #8), 3a 끝(PR #11). 11/27 백엔드 v1.4 반영 + Codex 전체 검토 중 작은 수정 반영(브랜치 `feature/v14-reply`): 입력 오류 601/603, `.env` 절대 경로, prod API 설명서 끔, AI Hub 행 차단 강화, 검색 개수 검사, 깨진 status.json 격리. 나머지 지적은 단계 3b · 5 · 6에 적음.
- Codex: 대기.
- Claude 11/28: 3b 끝 → IDF 차이 측정 끝 → 학습 코드(6-1) 끝(브랜치 `feature/dataset-register`, push 전). 일요일 학과 서버 명령은 `docs/work/server-train.md`(6-2)에 씀. 다음: `feature/dataset-register` push · dev PR(최의찬 승인 필요) → 최의찬이 서버에서 6-2 실행.
  - IDF 측정(11/28, 캐시 임베딩만, 숫자만): 전체 강의 IDF(rc-v1) vs 강의별 IDF(서비스). 검증 정답 상위 5/20 = 90.8%/98.75% vs 92.1%/98.54%, 검증 후보 20개 평균 겹침 93.3%, 어려운 오답 2,100개 중 224개(10.7%)가 바뀔 수 있음 → **차이 작음, 월요일 학습은 rc-v1 그대로.** 이후 `HybridSearcher`를 강의별 IDF로 바꾸는 것(서비스와 맞춤)과 시험셋 후보를 강의별 기준으로 만드는지 엄윤종 확인은 따로 제안.
- [x] **12/8 7.4.6 데이터 재수집**(엄윤종 · Claude, 브랜치 `feature/collection-jobs`, design-changes 20번): `modules/collect/`(`collect_sources` · `run_collect_job`), `POST /collection-jobs` 202 + collect-NNNN, `app/jobs/runner.py`에 핸들러 · 마무리 연결, `finalize_collection`(빠진 항목마다 602, 여러 번 불려도 한 번). 로컬 ruff · pytest 402 통과(2 건너뜀), 실제 MIT OCW 전사본 PDF 1개 받기 확인(60,591바이트, 없는 파일은 HTTP 404로 빠짐). 학과 서버 → ocw.mit.edu https 200 확인(12/8, 엄윤종). 남은 것: PR, 서버 반영(수집 중단 API는 없음, 7.4.9는 학습 작업만)
- 사람(최의찬): 끝 — rc-v1 zip 엄윤종 전달, slides-v4 코드 요청, 관리자 문의(답변 대기), 로컬 .env를 SQLite · ./data/local로, Gemini 키는 지금 키 · 본인 결제 하나로 개발 · 시연 모두 사용(실배포 없음, 11/26 결정), 설계 변경(design-changes.md) 팀 공유(11/26, 합의 답변 대기 — 3번은 백엔드 v1.4 임대 방식으로 바뀜). 11/27 [백엔드] v1.4 회신 · 엄윤종 PR #12 리뷰 메시지 보냄, [백엔드] 조율 메시지(서비스 우선 항목 1-1~1-4) 보냄 — `retrieval-v0.1.0` 태그는 12/1 push. 남음 — 단계 4 서버 올리기, AI Hub 5-2 전제 3가지 확인. (검증 480 검수는 엄윤종 단독으로 바뀜)

## 나중에 (Should, v1.0 이후)
- 청중이 넘긴 질문(AUDIENCE_REQUESTED)의 AI 답변을 강연자 API 응답에서도 빼기(지금은 화면에서만 빼고 철회는 409)
- 이웃 문맥 넓히기(앞뒤 300자보다 길게), 질문만 보는 Haiku 사전 판정(흐릿함 → 이관)은 선택지로 남김(12/15 측정: 답할 질문 20~26%를 흐릿하다고 봄)
- 7.4.14 자동 평가(design-changes 19): 시험셋 버전이 바뀌면 서빙 버전에 그 시험셋 평가가 없어 비교 · 전환이 막힌다. 비교는 대상이 model_version인 평가만 찾는데(deploy_rules.model_evaluation) 7.4.12 model_version 평가가 미구현(evaluations.py, 600)이라 손으로 평가할 길도 없다. 시험셋을 바꾸기 전에 이것부터 구현한다. 7.4.5 병합은 시험셋을 그대로 두므로 해당 없음.
- 교안 멀티모달(rc-v2): 서비스 쪽은 설계 변경 25번(12/15)으로 했다. 남은 것은 학습 데이터 쪽.
  학습용 OCW 교안도 같은 방식으로 다시 만들고 후보 · 오답 재생성, rc-v1과 정답 근거 포함률 비교. 설계 6.1.5 · 3장 변경이라 팀 합의 먼저(2026-11-26 피드백, 우선순위 Should).
