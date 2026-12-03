import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_select as ts  # noqa: E402

EV = "캐시 미스를 줄이려면 행렬을 블록으로 나눠 곱한다 블록 크기는 캐시 크기에 맞춘다"


def pair(lec, ev, label, q):
    return {"lecture_id": lec, "evidence_id": ev, "label": label, "question_text": q, "evidence_text": EV,
            "pair_id": f"{ev}:{label}"}


def test_one_question_per_chunk_and_range():
    pairs = []
    for i in range(4):
        # 글은 달라도 겹침은 같게(물음표 개수만 다름)
        pairs.append(pair("L1", f"c{i}", "ANSWERABLE", "캐시 미스 줄이려면 뭘 하면 돼요" + "?" * (i + 1)))
        pairs.append(pair("L1", f"c{i}", "INSUFFICIENT_EVIDENCE", f"블록 크기 정하는 공식이 {i}번 따로 있나요?"))
    picked, info = ts.select(pairs, per_a=1, per_ie=2, seed=1)
    evs = [p["evidence_id"] for p in picked]
    assert len(evs) == len(set(evs)) == 3
    assert sorted(p["label"] for p in picked).count("INSUFFICIENT_EVIDENCE") == 2
    assert info["short"] == {}


def test_out_of_range_and_duplicates_dropped():
    pairs = [
        pair("L1", "c0", "ANSWERABLE", "전혀 다른 이야기인 날씨는 어때요?"),  # 겹침 0 → 범위 밖
        pair("L1", "c1", "INSUFFICIENT_EVIDENCE", "블록 크기 정하는 공식이 따로 있나요?"),
        pair("L1", "c2", "INSUFFICIENT_EVIDENCE", "블록 크기 정하는 공식이 따로 있나요?"),
    ]
    picked, info = ts.select(pairs, per_a=1, per_ie=2, seed=1)
    assert info["dropped"] == {"out_of_range": 1, "duplicate_text": 1}
    assert info["short"] == {"L1": {"ANSWERABLE": 1, "INSUFFICIENT_EVIDENCE": 1}}
    assert len(picked) == 1


def test_looks_garbled():
    assert ts.looks_garbled("제목 " + '!#A$A%&()*+),-%A.A/0-1,%2A/0-1,%A3A!"42A5A !"6A$A%&()*+),-%A.A/0-1')
    assert not ts.looks_garbled("for (int i = 0; i < n; i++) { sum += a[i] * b[i]; } // 반복문")
    assert not ts.looks_garbled("캐시 미스를 줄이려면 행렬을 블록으로 나눠 곱한다")


def test_looks_garbled_short_fragments():
    # 줄 하나만 깨진 경우, 문장 속 몇 글자만 깨진 경우(12-02 라벨표에서 발견)
    assert ts.looks_garbled("캐싱\n최근 결과를 저장함.\n4$,'4\" -54,./6/ 7 16128 9\n캐시 적중이 2/3일 때")
    assert ts.looks_garbled('세 번째 줄은 %)")!,로 바꿀 수 없음.')
    assert not ts.looks_garbled('print("hello", x)  # 출력\nT(n) = 2T(n/2) + n, 적중률 2/3')
