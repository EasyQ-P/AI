"""배포모듈 (L3) 변환 — T-11 (7.4.15, ch04 4.4). 담당: 최의찬.

- export_fp16: 학습 체크포인트(fp32)를 fp16 model.safetensors로 바꿔 토크나이저 · 설정과 함께 저장한다.
- measure_latency: 학과 서버 GPU에서 질문 1개 + 후보 20쌍 추론을 반복해 p95(ms)를 잰다(기준 500 ms 이하, 4.4).
  가짜 문장만 쓰고 데이터는 읽지 않는다.
torch 부분은 torch_backend.py에 있고, 이 파일은 torch 없이 import된다(시험은 가짜 백엔드로).
"""

import hashlib
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Optional, Protocol

WEIGHTS_FILE = "model.safetensors"
EXPORT_META = "export_meta.json"
LATENCY_PAIRS = 20
LATENCY_REPEATS = 50


class ExportBackend(Protocol):
    def convert(self, checkpoint_dir: Path, output_dir: Path) -> None: ...

    def latencies_ms(self, model_dir: Path, n_pairs: int, repeats: int) -> list[float]: ...


def _default_backend() -> ExportBackend:
    from modules.export.torch_backend import TorchExportBackend  # torch는 변환 때만 import

    return TorchExportBackend()


def p95(values: Sequence[float]) -> float:
    """최근접 순위 방식 95번째 백분위수."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    return ordered[max(math.ceil(0.95 * len(ordered)) - 1, 0)]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def export_fp16(checkpoint: str, output_dir: Optional[Path] = None, backend: Optional[ExportBackend] = None) -> str:
    """fp32 체크포인트 → model.safetensors(fp16) 경로 (7.4.29). 실패는 작업 실행기가 604로 남긴다."""
    checkpoint_dir = Path(checkpoint)
    if not (checkpoint_dir / WEIGHTS_FILE).is_file():
        raise FileNotFoundError(f"{WEIGHTS_FILE} not found in checkpoint")
    output_dir = output_dir or checkpoint_dir.parent / "fp16"
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError("output directory is not empty")
    output_dir.mkdir(parents=True, exist_ok=True)
    (backend or _default_backend()).convert(checkpoint_dir, output_dir)
    weights = output_dir / WEIGHTS_FILE
    if not weights.is_file():
        raise RuntimeError(f"conversion did not write {WEIGHTS_FILE}")
    return str(weights)


def measure_latency(model_path: str, n_pairs: int = LATENCY_PAIRS, repeats: int = LATENCY_REPEATS,
                    backend: Optional[ExportBackend] = None) -> float:
    """질문 1개 + 근거 n_pairs개 추론 시간 p95(ms). model_path는 모델 폴더 또는 그 안의 model.safetensors."""
    model_dir = Path(model_path)
    if model_dir.is_file():
        model_dir = model_dir.parent
    return round(p95((backend or _default_backend()).latencies_ms(model_dir, n_pairs, repeats)), 2)
