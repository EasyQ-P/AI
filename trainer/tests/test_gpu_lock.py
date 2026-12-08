"""공용 GPU 파일 잠금과 작업 실행기 연동 시험."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import sessionmaker

from app.core.errors import Code, TrainerError
from app.core.gpu_lock import GpuLock, gpu_lock_path
from app.db import make_engine
from app.jobs import worker
from app.jobs.runner import JobRunner

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
TRAINER_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def factory(tmp_path: Path):
    url = f"sqlite:///{(tmp_path / 'registry' / 'registry.db').as_posix()}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    engine = make_engine(url)
    yield sessionmaker(engine)
    engine.dispose()


def test_acquire_release_and_holder_between_handles(tmp_path: Path) -> None:
    path = gpu_lock_path(tmp_path)
    first = GpuLock(path)
    second = GpuLock(path)

    assert first.try_acquire("job:train-0003") is True
    assert first.try_acquire("ignored") is True
    assert first.held is True
    assert first.holder() is None
    assert second.try_acquire("inference:export-0003") is False
    assert second.held is False
    assert second.holder() == "job:train-0003"

    first.release()
    first.release()
    assert first.held is False
    assert second.holder() is None
    assert second.try_acquire("inference:export-0003") is True
    second.release()


@pytest.mark.parametrize("shutdown", ["exit", "kill"])
def test_subprocess_lock_is_released_when_process_ends(tmp_path: Path, shutdown: str) -> None:
    path = gpu_lock_path(tmp_path)
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from app.core.gpu_lock import GpuLock\n"
        "lock = GpuLock(Path(sys.argv[1]))\n"
        "assert lock.try_acquire('inference:export-0003')\n"
        "print('ready', flush=True)\n"
        "sys.stdin.read(1)\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(TRAINER_DIR), env.get("PYTHONPATH", "")) if part
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        assert GpuLock(path).holder() == "inference:export-0003"
        if shutdown == "kill":
            process.kill()
        else:
            assert process.stdin is not None
            process.stdin.write("x")
            process.stdin.flush()
        process.wait(timeout=10)
        if shutdown == "exit":
            assert process.returncode == 0
        else:
            assert process.returncode != 0
        assert GpuLock(path).holder() is None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def test_runner_refuses_gpu_job_held_elsewhere(factory, tmp_path: Path) -> None:
    path = gpu_lock_path(tmp_path)
    external = GpuLock(path)
    assert external.try_acquire("inference:export-0003")
    runner = JobRunner(
        factory,
        tmp_path / "jobs",
        tmp_path / "logs",
        handlers={"train": "app.jobs.sample:steps"},
        finalizers={},
        gpu_lock_path=path,
    )

    try:
        with pytest.raises(TrainerError) as error:
            runner.submit("train", {})
        assert error.value.code == Code.GPU_BUSY
        assert error.value.msg == "GPU in use by inference:export-0003"
    finally:
        external.release()


def test_worker_fails_without_calling_handler_when_gpu_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = gpu_lock_path(tmp_path)
    external = GpuLock(path)
    assert external.try_acquire("inference:export-0003")
    job_dir = tmp_path / "jobs" / "train-0003"
    job_dir.mkdir(parents=True)
    (job_dir / "payload.json").write_text(
        json.dumps({"job_id": "train-0003", "type": "train", "gpu_lock_path": str(path)}),
        encoding="utf-8",
    )
    called = []

    def handler(_ctx: worker.JobContext) -> None:
        called.append(True)

    monkeypatch.setattr(worker, "load_handler", lambda _path: handler)
    try:
        assert worker.run(job_dir, "unused:handler") == 1
    finally:
        external.release()

    status = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
    assert called == []
    assert status["status"] == "FAILED"
    assert status["error"] == "GPU busy: inference:export-0003"
