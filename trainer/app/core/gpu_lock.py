"""GPU 0을 여러 프로세스가 함께 조정하기 위한 OS 파일 잠금."""

import os
from pathlib import Path
from typing import BinaryIO, Optional


class GpuLock:
    """프로세스가 종료되면 OS가 자동으로 해제하는 비차단 배타 잠금."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.owner_path = path.with_name(path.name + ".owner")
        self._file: Optional[BinaryIO] = None

    def try_acquire(self, owner: str) -> bool:
        """잠금을 즉시 시도하고 성공하면 소유자 정보를 기록한다."""
        if self.held:
            return True

        lock_file = self._open_lock_file()
        try:
            self._lock(lock_file)
        except OSError:
            lock_file.close()
            return False

        try:
            self.owner_path.write_text(owner, encoding="utf-8")
        except Exception:
            self._unlock(lock_file)
            lock_file.close()
            raise
        self._file = lock_file
        return True

    def release(self) -> None:
        """이 객체가 가진 잠금을 해제한다. 여러 번 호출해도 안전하다."""
        lock_file = self._file
        if lock_file is None:
            return
        try:
            try:
                self.owner_path.unlink()
            except OSError:
                pass
        finally:
            try:
                self._unlock(lock_file)
            finally:
                lock_file.close()
                self._file = None

    @property
    def held(self) -> bool:
        """이 객체가 잠금을 가지고 있는지 돌려준다."""
        return self._file is not None

    def holder(self) -> Optional[str]:
        """다른 핸들의 현재 소유자를 읽되, 확인용 잠금은 즉시 해제한다."""
        if self.held:
            return None

        probe = self._open_lock_file()
        try:
            try:
                self._lock(probe)
            except OSError:
                return self._read_owner()
            self._unlock(probe)
            return None
        finally:
            probe.close()

    def _open_lock_file(self) -> BinaryIO:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = self.path.open("a+b")
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        lock_file.seek(0)
        return lock_file

    @staticmethod
    def _lock(lock_file: BinaryIO) -> None:
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _unlock(lock_file: BinaryIO) -> None:
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _read_owner(self) -> str:
        try:
            owner = self.owner_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return "unknown"
        return owner or "unknown"


def gpu_lock_path(data_root: Path) -> Path:
    """공용 GPU 잠금 경로를 만들고 돌려준다."""
    path = data_root / "locks" / "gpu.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
