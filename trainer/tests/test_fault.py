"""장애 기록(T-20 · T-21): 번호가 겹치면 다음 번호로 다시 시도하고, 호출한 쪽의 변경은 남긴다."""

import json
from datetime import datetime, timezone

from app.db.models import RegFault, RegJob
from modules.fault import record_fault


def test_fault_id_skips_taken_number_and_keeps_caller_changes(api, tmp_path):
    _, factory = api
    with factory() as session:
        # 다른 스레드가 먼저 넣은 것처럼: 개수는 1인데 f-0002가 이미 있다
        session.add(RegFault(fault_id="f-0002", occurred_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                             code=600, module="other", job_id=None, message="earlier"))
        session.commit()

        session.add(RegJob(job_id="train-0001", type="train", status="FAILED"))
        session.flush()
        fault_id = record_fault(606, "train", "train-0001", "boom", session=session, log_dir=tmp_path / "logs")

    assert fault_id == "f-0003"
    with factory() as session:
        assert session.get(RegJob, "train-0001") is not None      # 호출한 쪽 변경이 같이 커밋됐다
        assert session.get(RegFault, "f-0003").message == "boom"
    files = (tmp_path / "logs").glob("fault-*.jsonl")
    lines = [json.loads(x) for f in files for x in f.read_text("utf-8").splitlines()]
    assert [x["fault_id"] for x in lines] == ["f-0003"]


def test_fault_ids_are_sequential(api, tmp_path):
    _, factory = api
    with factory() as session:
        ids = [record_fault(600, "api", None, f"m{i}", session=session, log_dir=tmp_path) for i in range(3)]
    assert ids == ["f-0001", "f-0002", "f-0003"]
