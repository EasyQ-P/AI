"""7.4.2 데이터셋 등록과 7.4.28 평가용 교안 조각 조회."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.api import datasets as datasets_api
from app.core import config as config_module
from app.core.config import Settings, get_settings
from app.db.models import RegDataset, RegEvalSlideChunk, RegFault, RegTestSet
from modules import dataset as dataset_module

KEY = {"X-API-Key": get_settings().trainer_api_key}


def train_row() -> dict:
    return {
        "pair_id": "pair-1",
        "course_id": "TRAIN_COURSE",
        "lecture_id": "TRAIN_COURSE_L01",
        "question_text": "학습 질문",
        "evidence_text": "학습 근거",
        "evidence_type": "DOCUMENT",
        "evidence_id": "train-e1",
        "page_no": 1,
        "start_ms": None,
        "end_ms": None,
        "label": "ANSWERABLE",
        "target": 1,
        "label_source": "LLM_HUMAN",
        "label_reviewer1": None,
        "label_reviewer2": None,
        "source": "MIT_OCW",
        "question_source": "SYNTHETIC",
        "gen_method": "ANSWERABLE",
        "is_hard_negative": False,
        "contains_aihub": False,
        "split": "TRAIN",
        "dataset_version": "draft",
        "question_lang": "ko",
        "evidence_lang": "ko",
        "question_type": "개념",
        "has_english_term": False,
    }


def eval_row(split: str, course_id: str, question_id: str) -> dict:
    evidence_id = f"{question_id}-e1"
    return {
        "eval_question_id": question_id,
        "course_id": course_id,
        "lecture_id": f"{course_id}_L01",
        "question_text": f"{split} 질문",
        "candidates": [{
            "evidence_id": evidence_id,
            "evidence_type": "DOCUMENT",
            "evidence_text": f"{split} 근거",
            "page_no": 2,
            "start_ms": None,
            "end_ms": None,
            "rank": 1,
        }],
        "label": "ANSWERABLE",
        "target": 1,
        "gold_evidence_ids": [evidence_id],
        "gold_in_candidates": True,
        "label_source": "HUMAN" if split == "TEST" else "LLM_HUMAN",
        "label_reviewer1": "ANSWERABLE" if split == "TEST" else None,
        "label_reviewer2": "ANSWERABLE" if split == "TEST" else None,
        "source": "MIT_OCW",
        "question_source": "SYNTHETIC",
        "split": split,
        "dataset_version": "draft",
        "question_lang": "ko",
        "question_type": "개념",
        "has_english_term": False,
    }


def write_jsonl(path: Path, rows: list) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def make_source(root: Path, name: str = "source") -> Path:
    source = root / "upload" / name
    source.mkdir(parents=True)
    write_jsonl(source / "train.jsonl", [train_row()])
    write_jsonl(source / "validation.jsonl", [eval_row("VALIDATION", "VAL_COURSE", "val-q1")])
    write_jsonl(source / "test.jsonl", [eval_row("TEST", "TEST_COURSE", "test-q1")])
    write_jsonl(source / "eval_reference_chunks.jsonl", [
        {
            "lecture_id": "IGNORED_L01",
            "course_id": "VAL_COURSE",
            "source_key": "val-p2-c0",
            "page_no": 2,
            "chunk_index": 0,
            "text": "검증 교안 조각",
        },
        {
            "lecture_id": "TEST_COURSE_L01",
            "source_key": "test-p2-c0",
            "page_no": 2,
            "chunk_index": 0,
            "text": "시험 교안 조각",
        },
    ])
    (source / "meta.json").write_text(
        json.dumps({"match_criteria": dataset_module.MATCH_CRITERIA}),
        encoding="utf-8",
    )
    return source


@pytest.fixture
def data_settings(tmp_path: Path, monkeypatch) -> Settings:
    settings = Settings(
        trainer_env="dev",
        trainer_api_key="test-key",
        data_root=tmp_path,
        registry_db_url="",
    )
    monkeypatch.setattr(datasets_api, "get_settings", lambda: settings)
    monkeypatch.setattr(dataset_module, "get_settings", lambda: settings)
    monkeypatch.setattr(config_module, "get_settings", lambda: settings)
    return settings


def register(client, source: Path):
    return client.post(
        "/api/v1/datasets",
        headers=KEY,
        json={
            "source_dir": str(source),
            "script_version": "build-dataset@1.0.0",
            "retrieval_config_version": "rc-v1",
            "change_note": "fake dataset",
        },
    )


def test_register_dataset_success(api, data_settings):
    client, factory = api
    source = make_source(data_settings.data_root)

    response = register(client, source)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["dataset_version"] == "ds-v1"
    assert data["validation_set_version"] == "val-v1"
    assert data["test_set_version"] == "test-v1"
    assert data["eval_slide_version"] == "es-v1"
    assert data["contains_aihub"] is False
    assert data["statistics"]["TRAIN"] == {
        "questions": 1,
        "label": {"ANSWERABLE": 1},
        "source": {"MIT_OCW": 1},
        "question_source": {"SYNTHETIC": 1},
        "pairs": 1,
    }
    assert data["courses_by_split"]["VALIDATION"] == ["VAL_COURSE"]
    assert data["gold_in_candidates_rate"] == {"VALIDATION": 1.0, "TEST": 1.0}
    assert data["errors"] == []
    destination = Path(data["storage_uri"])
    assert destination.is_dir()
    assert sorted(path.name for path in destination.iterdir()) == sorted(dataset_module.DATASET_FILES)
    with factory() as session:
        dataset = session.get(RegDataset, "ds-v1")
        assert dataset is not None and dataset.status == "READY"
        assert session.get(RegTestSet, "test-v1") is not None
        assert session.scalar(select(func.count()).select_from(RegEvalSlideChunk)) == 2


def test_test_rows_may_leave_second_reviewer_empty(api, data_settings):
    """design-changes 17: 2차 검수자는 표본 행만 채운다. 비어 있는 행과 채운 행이 섞여도 등록된다."""
    client, factory = api
    source = make_source(data_settings.data_root)
    sampled = eval_row("TEST", "TEST_COURSE", "test-q1")
    unsampled = eval_row("TEST", "TEST_COURSE", "test-q2")
    unsampled["label_reviewer2"] = None
    write_jsonl(source / "test.jsonl", [sampled, unsampled])

    response = register(client, source)

    assert response.status_code == 200
    assert response.json()["data"]["test_set_version"] == "test-v1"
    with factory() as session:
        assert session.get(RegTestSet, "test-v1") is not None


def test_source_outside_upload_is_601_and_records_fault(api, data_settings):
    client, factory = api
    source = make_source(data_settings.data_root, "inside")
    outside = data_settings.data_root / "outside"
    source.rename(outside)

    response = register(client, outside)

    assert response.status_code == 400
    body = response.json()
    assert body["result_code"] == 601
    assert body["data"]["errors"] == [{
        "file": "source_dir",
        "line": 0,
        "reason": "source_dir must be inside DATA_ROOT/upload",
    }]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(RegFault)) == 1


def mutate_missing_field(source: Path) -> None:
    row = train_row()
    del row["pair_id"]
    write_jsonl(source / "train.jsonl", [row])


def mutate_too_many_candidates(source: Path) -> None:
    row = eval_row("VALIDATION", "VAL_COURSE", "val-q1")
    row["candidates"] = [deepcopy(row["candidates"][0]) for _ in range(21)]
    write_jsonl(source / "validation.jsonl", [row])


def mutate_gold_outside_candidates(source: Path) -> None:
    row = eval_row("VALIDATION", "VAL_COURSE", "val-q1")
    row["gold_evidence_ids"] = ["missing-evidence"]
    write_jsonl(source / "validation.jsonl", [row])


def mutate_course_overlap(source: Path) -> None:
    write_jsonl(source / "validation.jsonl", [eval_row("VALIDATION", "TRAIN_COURSE", "val-q1")])


def mutate_test_not_human(source: Path) -> None:
    row = eval_row("TEST", "TEST_COURSE", "test-q1")
    row["label_source"] = "LLM_HUMAN"
    write_jsonl(source / "test.jsonl", [row])


def mutate_test_without_reviewer1(source: Path) -> None:
    row = eval_row("TEST", "TEST_COURSE", "test-q1")
    row["label_reviewer1"] = None
    write_jsonl(source / "test.jsonl", [row])


def mutate_test_invalid_reviewer2(source: Path) -> None:
    row = eval_row("TEST", "TEST_COURSE", "test-q1")
    row["label_reviewer2"] = "MAYBE"
    write_jsonl(source / "test.jsonl", [row])


def mutate_gold_on_non_answerable(source: Path) -> None:
    row = eval_row("VALIDATION", "VAL_COURSE", "val-q1")
    row["label"] = "INSUFFICIENT_EVIDENCE"
    row["target"] = 0
    write_jsonl(source / "validation.jsonl", [row])


def mutate_gold_flag_mismatch(source: Path) -> None:
    row = eval_row("VALIDATION", "VAL_COURSE", "val-q1")
    row["gold_in_candidates"] = False
    write_jsonl(source / "validation.jsonl", [row])


@pytest.mark.parametrize(
    "mutate",
    [
        mutate_missing_field,
        mutate_too_many_candidates,
        mutate_gold_outside_candidates,
        mutate_course_overlap,
        mutate_test_not_human,
        mutate_test_without_reviewer1,
        mutate_test_invalid_reviewer2,
        mutate_gold_on_non_answerable,
        mutate_gold_flag_mismatch,
    ],
)
def test_6_4_1_validation_failures_are_601(api, data_settings, mutate):
    client, _ = api
    source = make_source(data_settings.data_root)
    mutate(source)

    response = register(client, source)

    assert response.status_code == 400
    body = response.json()
    assert body["result_code"] == 601
    assert body["data"]["errors"]
    assert set(body["data"]["errors"][0]) == {"file", "line", "reason"}


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (mutate_test_without_reviewer1, "test labels require a human reviewer"),
        (mutate_test_invalid_reviewer2, "label_reviewer2 is invalid"),
    ],
)
def test_test_reviewer_errors_have_specific_reason(api, data_settings, mutate, reason):
    client, _ = api
    source = make_source(data_settings.data_root)
    mutate(source)

    response = register(client, source)

    assert response.status_code == 400
    reasons = [error["reason"] for error in response.json()["data"]["errors"]]
    assert reasons == [reason]


def test_aihub_row_in_validation_is_601_even_without_contains_field(api, data_settings):
    client, _ = api
    source = make_source(data_settings.data_root)
    row = eval_row("VALIDATION", "VAL_COURSE", "val-q1")
    row["source"] = "AIHUB"
    assert "contains_aihub" not in row
    write_jsonl(source / "validation.jsonl", [row])

    response = register(client, source)

    assert response.status_code == 400
    assert response.json()["result_code"] == 601


def test_identical_content_reuses_eval_versions(api, data_settings):
    client, factory = api
    first = make_source(data_settings.data_root, "first")
    second = make_source(data_settings.data_root, "second")

    first_data = register(client, first).json()["data"]
    second_response = register(client, second)
    second_data = second_response.json()["data"]

    assert second_response.status_code == 200
    assert second_data["dataset_version"] == "ds-v2"
    assert second_data["validation_set_version"] == first_data["validation_set_version"]
    assert second_data["test_set_version"] == first_data["test_set_version"]
    assert second_data["eval_slide_version"] == first_data["eval_slide_version"]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(RegTestSet)) == 1
        assert session.scalar(select(func.count()).select_from(RegEvalSlideChunk)) == 2


def test_temp_directory_is_cleaned_when_copy_fails(api, data_settings, monkeypatch):
    _, factory = api
    source = make_source(data_settings.data_root)
    report = dataset_module.validate_dataset(source)

    def fail_copy(*_args, **_kwargs):
        raise OSError("copy failed")

    monkeypatch.setattr(dataset_module.shutil, "copy2", fail_copy)
    with factory() as session, pytest.raises(OSError, match="copy failed"):
        dataset_module.register_validated_dataset(
            session,
            source,
            report,
            "build-dataset@1.0.0",
            "rc-v1",
            "fake dataset",
        )
    datasets_root = data_settings.data_root / "datasets"
    assert list(datasets_root.iterdir()) == []


def test_eval_chunk_course_id_derivation_and_non_eval_rejection(api, data_settings):
    client, factory = api
    source = make_source(data_settings.data_root)
    response = register(client, source)
    assert response.status_code == 200
    with factory() as session:
        chunks = session.scalars(select(RegEvalSlideChunk).order_by(RegEvalSlideChunk.chunk_key)).all()
        assert {chunk.course_id for chunk in chunks} == {"VAL_COURSE", "TEST_COURSE"}

    invalid = make_source(data_settings.data_root, "invalid")
    write_jsonl(invalid / "eval_reference_chunks.jsonl", [{
        "lecture_id": "TRAIN_COURSE_L01",
        "source_key": "train-p1-c0",
        "page_no": 1,
        "chunk_index": 0,
        "text": "학습 강좌 조각",
    }])
    rejected = register(client, invalid)
    assert rejected.status_code == 400
    assert rejected.json()["result_code"] == 601


def test_eval_slide_chunks_output_and_since_version(api, data_settings):
    client, _ = api
    source = make_source(data_settings.data_root)
    assert register(client, source).status_code == 200

    response = client.get("/api/v1/eval-slide-chunks", headers=KEY)
    data = response.json()["data"]
    assert response.status_code == 200
    assert data["eval_slide_version"] == "es-v1"
    assert data["match_rule"] == {"ngram": 5, "chunk_overlap": 0.8, "session_ratio": 0.3}
    assert data["chunks"] == [
        {
            "chunk_key": "test-p2-c0",
            "course_id": "TEST_COURSE",
            "page_no": 2,
            "text": "시험 교안 조각",
        },
        {
            "chunk_key": "val-p2-c0",
            "course_id": "VAL_COURSE",
            "page_no": 2,
            "text": "검증 교안 조각",
        },
    ]

    unchanged = client.get(
        "/api/v1/eval-slide-chunks",
        params={"since_version": "es-v1"},
        headers=KEY,
    ).json()["data"]
    assert unchanged["eval_slide_version"] == "es-v1"
    assert unchanged["chunks"] == []


def test_meta_match_criteria_must_equal_design_values(api, data_settings):
    client, _ = api
    source = make_source(data_settings.data_root)
    (source / "meta.json").write_text(
        json.dumps({"match_criteria": {"shingle_words": 4, "chunk_match_ratio": 0.8, "lecture_flag_ratio": 0.3}}),
        encoding="utf-8",
    )

    response = register(client, source)

    assert response.status_code == 400
    assert response.json()["result_code"] == 601


def test_register_without_test_set(api, data_settings):
    """design-changes 9번: test.jsonl이 없으면 test_set_version = null로 등록한다."""
    client, factory = api
    source = make_source(data_settings.data_root)
    (source / "test.jsonl").unlink()
    write_jsonl(source / "eval_reference_chunks.jsonl", [{
        "lecture_id": "VAL_COURSE_L01", "source_key": "val-p2-c0", "page_no": 2, "chunk_index": 0,
        "text": "검증 교안 조각",
    }])

    response = register(client, source)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["test_set_version"] is None
    assert "TEST" not in data["statistics"]
    assert "TEST" not in data["courses_by_split"]
    assert data["gold_in_candidates_rate"] == {"VALIDATION": 1.0}
    assert "test.jsonl" not in {path.name for path in Path(data["storage_uri"]).iterdir()}
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(RegTestSet)) == 0

    listed = client.get("/api/v1/datasets", headers=KEY).json()["data"]["datasets"]
    assert listed[0]["test_set_version"] is None and listed[0]["test_use_count"] is None
    detail = client.get(f"/api/v1/datasets/{data['dataset_version']}", headers=KEY)
    assert detail.status_code == 200 and detail.json()["data"]["test_set_version"] is None

    # 시험셋을 더해 다시 등록하면 검증셋 버전은 이어 쓰고 시험셋 버전이 새로 생긴다
    with_test = make_source(data_settings.data_root, "with-test")
    second = register(client, with_test).json()["data"]
    assert second["validation_set_version"] == data["validation_set_version"]
    assert second["test_set_version"] == "test-v1"


def test_dataset_version_field_does_not_change_content_hash(api, data_settings):
    """행의 dataset_version 꼬리표만 다르면 같은 검증셋으로 본다."""
    client, _ = api
    first = make_source(data_settings.data_root, "first")
    second = make_source(data_settings.data_root, "second")
    row = eval_row("VALIDATION", "VAL_COURSE", "val-q1")
    row["dataset_version"] = "ds-draft-6"
    write_jsonl(second / "validation.jsonl", [row])

    first_data = register(client, first).json()["data"]
    second_data = register(client, second).json()["data"]

    assert second_data["validation_set_version"] == first_data["validation_set_version"]


def public_row(source: str) -> dict:
    row = train_row()
    row.update(pair_id=f"{source.lower()}-1", source=source, question_source="PUBLIC", gen_method="PUBLIC",
               label_source="PUBLIC", contains_aihub=source == "AIHUB")
    for name in dataset_module.PUBLIC_NULLABLE_FIELDS:
        row[name] = None
    return row


@pytest.mark.parametrize("source", ["SQUAD", "AIHUB"])
def test_public_train_rows_may_leave_course_and_analysis_fields_null(api, data_settings, source):
    client, factory = api
    source_dir = make_source(data_settings.data_root)
    write_jsonl(source_dir / "train.jsonl", [train_row(), public_row(source)])

    response = register(client, source_dir)

    assert response.status_code == 200, response.json()
    data = response.json()["data"]
    with factory() as session:
        dataset = session.get(RegDataset, data["dataset_version"])
        assert dataset.courses_by_split["TRAIN"] == ["TRAIN_COURSE"]
        assert dataset.contains_aihub is (source == "AIHUB")


@pytest.mark.parametrize("field", list(dataset_module.PUBLIC_NULLABLE_FIELDS))
def test_mit_ocw_train_row_still_needs_course_and_analysis_fields(api, data_settings, field):
    client, _ = api
    source_dir = make_source(data_settings.data_root)
    row = train_row()
    row[field] = None
    write_jsonl(source_dir / "train.jsonl", [row])

    response = register(client, source_dir)

    assert response.json()["result_code"] == 601
    reasons = [error["reason"] for error in response.json()["data"]["errors"]]
    assert any(field in reason for reason in reasons)


def test_public_row_with_wrong_non_null_value_is_601(api, data_settings):
    client, _ = api
    source_dir = make_source(data_settings.data_root)
    row = public_row("SQUAD")
    row["question_type"] = "없는유형"
    write_jsonl(source_dir / "train.jsonl", [train_row(), row])

    assert register(client, source_dir).json()["result_code"] == 601
