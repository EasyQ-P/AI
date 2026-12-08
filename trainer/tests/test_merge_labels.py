"""7.4.5 검수 라벨 병합(6.4.3, design-changes 21번)."""

import json
from pathlib import Path

import pytest
from sqlalchemy import func, select
from test_dataset_register import KEY, make_source, register
from test_dataset_register import data_settings as data_settings  # noqa: F401  (픽스처 재사용)

from app.db.models import RegDataset, RegMergeRequest
from modules import dataset as dataset_module
from modules.dataset import mask_pii


def item(question: str, evidence: str, label: str = "ANSWERABLE", course: str = "svc-A") -> dict:
    return {"question_text": question, "evidence_id": "svc-ev-1", "evidence_type": "TRANSCRIPT",
            "evidence_text": evidence, "page_no": None, "start_ms": 1000, "end_ms": 2000, "course_id": course,
            "label": label, "event_type": "AUDIENCE_HELPFUL"}


ITEMS = [
    item("Heap이 뭔가요?", "A heap is a tree based structure that keeps order"),           # 더함
    item("다른 질문입니다", "unrelated evidence text about sorting arrays", "INSUFFICIENT_EVIDENCE"),  # 더함
    item("교수님은 이 방법 좋아하세요?", "we compare two methods in this lecture", "OPINION", "svc-B"),  # 더함
    item("제 번호 010-1234-5678로 연락 주세요", "phone evidence text for masking"),       # 새로 가림 → masked
    item("겹치는 근거 질문", "검증 교안 조각"),                                           # 평가용 조각 → 겹침
    item("TEST 질문", "some other evidence for the test question"),                    # 시험 질문 → 겹침
    item("Heap이 뭔가요?", "A heap is a tree based structure that keeps order"),       # 중복 → skipped
    item("충돌 질문", "conflicting evidence text here", "ANSWERABLE"),                # 라벨 충돌 → 둘 다 skipped
    item("충돌 질문", "conflicting evidence text here", "OPINION"),
    item("[MASK] 학생이 물어본 질문 내용", "already masked by backend evidence", course="svc-B"),  # 더함
]


@pytest.fixture
def base(api, data_settings):  # noqa: F811
    client, factory = api
    assert register(client, make_source(data_settings.data_root)).status_code == 200  # ds-v1
    return client, factory, data_settings


def merge(client, items, request_id="merge-1", version="ds-v1"):
    return client.post(f"/api/v1/datasets/{version}/reviewed-labels", headers=KEY,
                       json={"request_id": request_id, "items": items, "description": "시연 피드백"})


def test_mask_pii():
    assert mask_pii("메일 a.b@gachon.ac.kr, 전화 010-1234-5678, 학번 202312345") == (
        "메일 [MASK], 전화 [MASK], 학번 [MASK]", 3)
    assert mask_pii("2^31 = 2147483648, 3.14, [MASK]") == ("2^31 = 2147483648, 3.14, [MASK]", 0)


def test_merge_adds_only_to_train_and_counts(base):
    client, factory, _ = base
    body = merge(client, ITEMS).json()
    assert body["result_code"] == 200, body
    assert body["data"] == {"dataset_version": "ds-v2", "added": 4, "excluded_overlap": 2, "masked": 1,
                            "skipped": 3}
    with factory() as session:
        merged = session.get(RegDataset, "ds-v2")
        original = session.get(RegDataset, "ds-v1")
        assert merged.parent_version == "ds-v1" and merged.status == "READY"
        assert (merged.validation_set_version, merged.test_set_version, merged.eval_slide_version) == (
            original.validation_set_version, original.test_set_version, original.eval_slide_version)
        assert merged.change_note == "시연 피드백"
        assert merged.statistics["TRAIN"]["pairs"] == 5
        assert merged.statistics["TRAIN"]["source"] == {"FEEDBACK": 4, "MIT_OCW": 1}
        request = session.get(RegMergeRequest, "merge-1")
        assert request.result_version == "ds-v2" and request.added == 4
    folder = Path(merged.storage_uri)
    for name in ("validation.jsonl", "test.jsonl"):  # 검증 · 시험셋은 그대로
        assert (folder / name).read_bytes() == (Path(original.storage_uri) / name).read_bytes()
    text = (folder / "train.jsonl").read_text(encoding="utf-8")
    assert "svc-" not in text  # 서비스 ID는 남기지 않는다
    rows = [json.loads(line) for line in text.splitlines()][1:]
    assert [r["target"] for r in rows] == [1, 0, 0, 1]
    assert {r["source"] for r in rows} == {"FEEDBACK"} and all(r["label_source"] == "HUMAN" for r in rows)
    assert rows[0]["course_id"] == rows[1]["course_id"] != rows[2]["course_id"] == rows[3]["course_id"]
    assert len({r["evidence_id"] for r in rows}) == 4 and all(r["evidence_id"].startswith("fb-") for r in rows)
    assert rows[0]["has_english_term"] is True and rows[0]["question_lang"] == "ko"
    assert rows[0]["lecture_id"] is None and rows[0]["question_type"] is None
    assert not dataset_module.validate_dataset(folder).errors


def test_same_request_id_returns_previous_result(base):
    client, factory, _ = base
    first = merge(client, ITEMS).json()["data"]
    again = merge(client, ITEMS[:1]).json()
    assert again["result_code"] == 200 and again["data"] == first
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(RegDataset)) == 2


def test_pairs_already_in_base_train_are_skipped(base):
    client, _, _ = base
    merge(client, ITEMS)  # ds-v2
    flipped = {**ITEMS[0], "label": "INSUFFICIENT_EVIDENCE"}  # 앞선 병합의 쌍, 라벨만 다름
    data = merge(client, [ITEMS[0], flipped, ITEMS[1]], request_id="merge-2", version="ds-v2").json()["data"]
    assert data == {"dataset_version": "ds-v2", "added": 0, "excluded_overlap": 0, "masked": 0, "skipped": 3}


def test_reused_request_id_on_other_base_is_603(base):
    client, _, _ = base
    merge(client, ITEMS)
    assert merge(client, ITEMS, version="ds-v2").json()["result_code"] == 603


def test_failed_folder_move_rolls_back_dataset_and_request(base, monkeypatch):
    _, factory, settings = base

    def broken_rename(self, target):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "rename", broken_rename)
    with factory() as session, pytest.raises(OSError):
        dataset_module.merge_labels("ds-v1", ITEMS, "merge-1", session=session)
    with factory() as session:
        assert session.get(RegDataset, "ds-v2") is None and session.get(RegMergeRequest, "merge-1") is None
    assert not [p for p in (settings.data_root / "datasets").iterdir() if p.name.startswith(".")]


def test_nothing_to_add_keeps_base_version(base):
    client, factory, _ = base
    data = merge(client, [ITEMS[3], ITEMS[4]]).json()["data"]
    assert data == {"dataset_version": "ds-v1", "added": 0, "excluded_overlap": 1, "masked": 1, "skipped": 0}
    with factory() as session:
        assert session.get(RegDataset, "ds-v2") is None
        assert session.get(RegMergeRequest, "merge-1").result_version is None


@pytest.mark.parametrize(("bad", "reason"), [
    ({"label": "MAYBE"}, "label is invalid"),
    ({"question_text": ""}, "question_text must be a non-empty string"),
    ({"start_ms": "1s"}, "start_ms must be an integer or null"),
])
def test_invalid_item_is_601_with_index(base, bad, reason):
    client, factory, _ = base
    body = merge(client, [ITEMS[0], {**ITEMS[1], **bad}]).json()
    assert body["result_code"] == 601
    assert body["data"]["errors"] == [{"file": "items", "line": 1, "reason": reason}]
    with factory() as session:
        assert session.get(RegDataset, "ds-v2") is None and session.get(RegMergeRequest, "merge-1") is None


def test_unknown_base_is_613(base):
    assert merge(base[0], ITEMS, version="ds-v9").json()["result_code"] == 613
