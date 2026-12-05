"""학습서버 실행 로그 {DATA_ROOT}/logs/trainer-{date}.jsonl (7.4.29 표 7.19, 8.3.1 · 8.3.2).

8.3.2 공통 필드(service = training)로 작업 시작 · 단계 전환 · 완료와 등록 · 배포 전환 · 롤백을 남긴다.
API 프로세스만 쓴다(작업 프로세스는 쓰지 않는다 → 여러 프로세스가 같은 파일에 쓰지 않는다).
질문 · 근거 원문, API 키는 넣지 않는다. 로그를 쓰지 못해도 요청 · 작업은 멈추지 않는다(stderr로만 알림).
"""

import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

LEVELS = ("INFO", "WARN", "ERROR")


def log_event(event: str, message: str, *, level: str = "INFO", code: str = "OK",
              job_id: Optional[str] = None, request_id: Optional[str] = None,
              duration_ms: Optional[int] = None, meta: Optional[dict] = None,
              log_dir: Optional[Path] = None) -> None:
    if log_dir is None:
        from app.core.config import get_settings

        log_dir = get_settings().data_root / "logs"
    now = datetime.now(timezone.utc)
    request_id = request_id or str(uuid.uuid4())
    line = {
        "timestamp": now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z",
        "level": level if level in LEVELS else "INFO",
        "service": "training",
        "event": event,
        "request_id": request_id,
        "trace_id": request_id,
        "job_ref": job_id,
        "duration_ms": duration_ms,
        "code": code,
        "message": message,
        "meta": meta or {},
    }
    try:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        with (Path(log_dir) / f"trainer-{now:%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"trainer log write failed: {type(exc).__name__}", file=sys.stderr)
