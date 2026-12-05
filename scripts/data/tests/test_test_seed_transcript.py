import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_seed_transcript as ts  # noqa: E402


def test_seed_rows_order_times_and_skip_slides():
    docs = {
        "L_T0002": ("발화 T0002", " 둘째 "),
        "L_T0001": ("발화 T0001", "첫째"),
        "L_D3_1": ("교안 3쪽", "교안 글"),
    }
    rows = ts.seed_rows("L", docs)
    assert [r["evidence_id"] for r in rows] == ["L_T0001", "L_T0002"]
    assert [(r["start_ms"], r["end_ms"]) for r in rows] == [(0, 30000), (30000, 60000)]
    assert rows[1]["text"] == "둘째"
    assert ts.evidence_id_from_ms("L", rows[1]["start_ms"]) == "L_T0002"


def test_seed_rows_rejects_gap_and_empty():
    with pytest.raises(ValueError):
        ts.seed_rows("L", {"L_T0001": ("", "a"), "L_T0003": ("", "b")})
    with pytest.raises(ValueError):
        ts.seed_rows("L", {"L_T0001": ("", "  ")})
    with pytest.raises(ValueError):
        ts.evidence_id_from_ms("L", 12345)
