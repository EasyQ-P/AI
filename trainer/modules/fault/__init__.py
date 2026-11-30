"""장애기록모듈 — T-20, T-21. 담당: 최의찬.

레지스트리 DB(reg_faults)와 장애 로그 파일({DATA_ROOT}/logs/fault-{date}.jsonl, 8.4)에 같이 남긴다.
message에는 원문(질문 · 근거 · AI Hub 텍스트)이나 API 키를 넣지 않는다.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import RegFault

MAX_MESSAGE = 2000
ID_RETRIES = 5


def record_fault(code: int, module: str, job_id: Optional[str], message: str, *,
                 session: Optional[Session] = None, log_dir: Optional[Path] = None) -> str:
    """장애 한 건을 남기고 fault_id(f-NNNN)를 돌려준다(7.4.29). 커밋은 이 함수가 한다.

    session · log_dir을 주지 않으면 앱 설정의 레지스트리 DB와 {DATA_ROOT}/logs를 쓴다.
    """
    if session is None:
        from app.db import get_sessionmaker

        with get_sessionmaker()() as own:
            return record_fault(code, module, job_id, message, session=own, log_dir=log_dir)
    if log_dir is None:
        from app.core.config import get_settings

        log_dir = get_settings().data_root / "logs"

    occurred_at = datetime.now(timezone.utc)
    text = message[:MAX_MESSAGE]
    # 번호는 개수 + 1. 다른 스레드(작업 동기화 · 요청 처리)가 같은 번호를 먼저 넣었으면 다음 번호로 다시 시도한다.
    # SAVEPOINT 안에서 넣어, 충돌해도 호출한 쪽이 같은 세션에서 바꾼 내용(작업 상태 등)은 그대로 남는다.
    for attempt in range(ID_RETRIES):
        count = session.scalar(select(func.count()).select_from(RegFault)) or 0
        fault_id = f"f-{count + 1 + attempt:04d}"
        try:
            with session.begin_nested():
                session.add(RegFault(fault_id=fault_id, occurred_at=occurred_at, code=code, module=module,
                                     job_id=job_id, message=text))
            break
        except IntegrityError:
            if attempt + 1 == ID_RETRIES:
                raise
    session.commit()

    log_dir.mkdir(parents=True, exist_ok=True)
    line = {"fault_id": fault_id, "occurred_at": occurred_at.isoformat(), "code": code,
            "module": module, "job_id": job_id, "message": text}
    with (log_dir / f"fault-{occurred_at:%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(line, ensure_ascii=False) + "\n")
    return fault_id
