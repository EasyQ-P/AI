"""데이터셋 관리 모듈 (T-01~T-04, T-22; 7.4.29)."""

import hashlib
import json
import re
import shutil
import tempfile
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import RegDataset, RegEvalSlideChunk, RegMergeRequest, RegTestSet

TRAIN_FILE = "train.jsonl"
VALIDATION_FILE = "validation.jsonl"
TEST_FILE = "test.jsonl"
EVAL_CHUNKS_FILE = "eval_reference_chunks.jsonl"
EVAL_META_FILE = "meta.json"
DATASET_FILES = (TRAIN_FILE, VALIDATION_FILE, TEST_FILE, EVAL_CHUNKS_FILE, EVAL_META_FILE)
# 시험셋은 선택(design-changes 9번): 없으면 test_set_version = null, auto_pipeline=false 학습만 허용
OPTIONAL_FILES = (TEST_FILE,)
# 내용 해시에서 빼는 필드: 같은 내용을 다시 만들 때 붙는 꼬리표라 버전 재사용 판단에 쓰지 않는다
HASH_IGNORED_FIELDS = ("dataset_version",)

LABELS = ("ANSWERABLE", "INSUFFICIENT_EVIDENCE", "OPINION")
EVIDENCE_TYPES = ("DOCUMENT", "TRANSCRIPT")
LABEL_SOURCES = ("HUMAN", "LLM", "LLM_HUMAN", "PUBLIC")
TRAIN_SOURCES = ("MIT_OCW", "SQUAD", "AIHUB", "SELF_RECORDING", "FEEDBACK")
TRAIN_QUESTION_SOURCES = ("SYNTHETIC", "HUMAN", "STUDENT", "PUBLIC", "FEEDBACK")
EVAL_SOURCES = ("MIT_OCW", "SELF_RECORDING")
EVAL_QUESTION_SOURCES = ("SYNTHETIC", "HUMAN", "STUDENT")
GEN_METHODS = ("ANSWERABLE", "HARD_NEGATIVE", "OUT_OF_SCOPE", "OPINION", "PUBLIC")
LANGUAGES = ("ko", "en")
QUESTION_TYPES = ("개념", "방법", "이유", "비교", "예시", "운영", "의견")

TRAIN_FIELDS = (
    "pair_id",
    "course_id",
    "lecture_id",
    "question_text",
    "evidence_text",
    "evidence_type",
    "evidence_id",
    "page_no",
    "start_ms",
    "end_ms",
    "label",
    "target",
    "label_source",
    "label_reviewer1",
    "label_reviewer2",
    "source",
    "question_source",
    "gen_method",
    "is_hard_negative",
    "contains_aihub",
    "split",
    "dataset_version",
    "question_lang",
    "evidence_lang",
    "question_type",
    "has_english_term",
)
EVAL_FIELDS = (
    "eval_question_id",
    "course_id",
    "lecture_id",
    "question_text",
    "candidates",
    "label",
    "target",
    "gold_evidence_ids",
    "gold_in_candidates",
    "label_source",
    "label_reviewer1",
    "label_reviewer2",
    "source",
    "question_source",
    "split",
    "dataset_version",
    "question_lang",
    "question_type",
    "has_english_term",
)
CANDIDATE_FIELDS = (
    "evidence_id",
    "evidence_type",
    "evidence_text",
    "page_no",
    "start_ms",
    "end_ms",
    "rank",
)
EVAL_CHUNK_FIELDS = ("lecture_id", "source_key", "page_no", "chunk_index", "text")
# 공개 데이터(SQuAD · AI Hub) 학습 행은 강좌 · 강의 · 분석 필드가 원래 없다 → null 허용(design-changes 13번).
# 학습은 question_text · evidence_text · target만 읽고, 공개 데이터는 학습셋에만 있어 분할 · 분석에도 쓰이지 않는다.
PUBLIC_TRAIN_SOURCES = ("SQUAD", "AIHUB")
PUBLIC_NULLABLE_FIELDS = ("course_id", "lecture_id", "question_type", "has_english_term")
MATCH_CRITERIA = {"shingle_words": 5, "chunk_match_ratio": 0.8, "lecture_flag_ratio": 0.3}


@dataclass
class ValidationIssue:
    file: str
    line: int
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {"file": self.file, "line": self.line, "reason": self.reason}


@dataclass
class EvalSlideChunk:
    chunk_key: str
    course_id: str
    page_no: Optional[int]
    text: str


@dataclass
class ValidationReport:
    errors: list[ValidationIssue] = field(default_factory=list)
    statistics: dict[str, Any] = field(default_factory=dict)
    courses_by_split: dict[str, list[str]] = field(default_factory=dict)
    gold_in_candidates_rate: dict[str, float] = field(default_factory=dict)
    contains_aihub: bool = False
    content_hashes: dict[str, str] = field(default_factory=dict)
    eval_chunks: list[EvalSlideChunk] = field(default_factory=list)
    eval_chunks_hash: str = ""
    has_test: bool = False


@dataclass
class RegistrationResult:
    dataset_version: str
    validation_set_version: str
    test_set_version: Optional[str]
    eval_slide_version: str
    contains_aihub: bool
    storage_uri: str
    statistics: dict[str, Any]
    courses_by_split: dict[str, list[str]]
    gold_in_candidates_rate: dict[str, float]


def _is_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_optional_int(value: Any) -> bool:
    return value is None or _is_int(value)


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_aihub_row(row: Any) -> bool:
    """scripts/search/common.py:is_aihub_row와 같은 판정 규칙."""
    if not isinstance(row, dict):
        return True
    flag = row.get("contains_aihub")
    if flag is not None and flag is not False:
        if not (isinstance(flag, (int, str)) and str(flag).strip().lower() in ("0", "false", "")):
            return True
    return str(row.get("source", "")).strip().upper() == "AIHUB"


def _content_hash(path: Path) -> str:
    """JSONL 내용 해시. 행 순서는 지키고, 키 순서 · 공백 · HASH_IGNORED_FIELDS는 보지 않는다."""
    digest = hashlib.sha256()
    with path.open("r", encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            row = json.loads(line)
            if isinstance(row, dict):
                row = {key: value for key, value in row.items() if key not in HASH_IGNORED_FIELDS}
            digest.update(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def _chunks_hash(chunks: Iterable[EvalSlideChunk]) -> str:
    records = [
        {
            "chunk_key": chunk.chunk_key,
            "course_id": chunk.course_id,
            "page_no": chunk.page_no,
            "text": chunk.text,
        }
        for chunk in chunks
    ]
    records.sort(key=lambda row: row["chunk_key"])
    payload = json.dumps(records, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _add_error(report: ValidationReport, file_name: str, line: int, reason: str) -> None:
    report.errors.append(ValidationIssue(file=file_name, line=line, reason=reason))


def _read_jsonl(path: Path, report: ValidationReport) -> list[tuple[int, Any]]:
    rows: list[tuple[int, Any]] = []
    if not path.is_file():
        _add_error(report, path.name, 0, "required file is missing")
        return rows
    try:
        with path.open("r", encoding="utf-8") as source:
            for line_number, line in enumerate(source, start=1):
                if not line.strip():
                    continue
                try:
                    rows.append((line_number, json.loads(line)))
                except (json.JSONDecodeError, UnicodeError):
                    _add_error(report, path.name, line_number, "invalid JSON line")
    except (OSError, UnicodeError):
        _add_error(report, path.name, 0, "file cannot be read")
    return rows


def _missing_fields(row: dict[str, Any], required: Sequence[str]) -> list[str]:
    return [name for name in required if name not in row]


def _validate_common_fields(
    row: dict[str, Any], file_name: str, line: int, report: ValidationReport, nullable: Sequence[str] = ()
) -> None:
    """nullable에 든 필드는 값이 null이면 검사하지 않는다(공개 데이터 학습 행)."""

    def skip(name: str) -> bool:
        return name in nullable and row.get(name) is None

    string_fields = ("course_id", "lecture_id", "question_text", "dataset_version")
    for name in string_fields:
        if not skip(name) and not _is_string(row.get(name)):
            _add_error(report, file_name, line, f"{name} must be a non-empty string")
    if row.get("label") not in LABELS:
        _add_error(report, file_name, line, "label is invalid")
    expected_target = 1 if row.get("label") == "ANSWERABLE" else 0
    if not _is_int(row.get("target")) or row.get("target") != expected_target:
        _add_error(report, file_name, line, "target does not match label")
    if row.get("question_lang") not in LANGUAGES:
        _add_error(report, file_name, line, "question_lang is invalid")
    if not skip("question_type") and row.get("question_type") not in QUESTION_TYPES:
        _add_error(report, file_name, line, "question_type is invalid")
    if not skip("has_english_term") and not _is_bool(row.get("has_english_term")):
        _add_error(report, file_name, line, "has_english_term must be boolean")


def _validate_train_row(row: Any, line: int, report: ValidationReport) -> bool:
    file_name = TRAIN_FILE
    if not isinstance(row, dict):
        _add_error(report, file_name, line, "row must be an object")
        return False
    missing = _missing_fields(row, TRAIN_FIELDS)
    if missing:
        _add_error(report, file_name, line, f"missing required fields: {', '.join(missing)}")
        return False
    nullable: Sequence[str] = ()
    if row.get("source") in PUBLIC_TRAIN_SOURCES:
        nullable = PUBLIC_NULLABLE_FIELDS
    elif row.get("source") == "FEEDBACK":  # 병합한 피드백 행(design-changes 21번)
        nullable = FEEDBACK_NULLABLE_FIELDS
    _validate_common_fields(row, file_name, line, report, nullable)
    for name in ("pair_id", "evidence_text", "evidence_id"):
        if not _is_string(row.get(name)):
            _add_error(report, file_name, line, f"{name} must be a non-empty string")
    if row.get("evidence_type") not in EVIDENCE_TYPES:
        _add_error(report, file_name, line, "evidence_type is invalid")
    for name in ("page_no", "start_ms", "end_ms"):
        if not _is_optional_int(row.get(name)):
            _add_error(report, file_name, line, f"{name} must be an integer or null")
    if row.get("label_source") not in LABEL_SOURCES:
        _add_error(report, file_name, line, "label_source is invalid")
    for name in ("label_reviewer1", "label_reviewer2"):
        if row.get(name) is not None and row.get(name) not in LABELS:
            _add_error(report, file_name, line, f"{name} is invalid")
    if row.get("source") not in TRAIN_SOURCES:
        _add_error(report, file_name, line, "source is invalid")
    if row.get("question_source") not in TRAIN_QUESTION_SOURCES:
        _add_error(report, file_name, line, "question_source is invalid")
    if row.get("gen_method") not in GEN_METHODS:
        _add_error(report, file_name, line, "gen_method is invalid")
    for name in ("is_hard_negative", "contains_aihub"):
        if not _is_bool(row.get(name)):
            _add_error(report, file_name, line, f"{name} must be boolean")
    if row.get("split") != "TRAIN":
        _add_error(report, file_name, line, "split must be TRAIN")
    if row.get("evidence_lang") not in LANGUAGES:
        _add_error(report, file_name, line, "evidence_lang is invalid")
    return True


def _validate_candidate(candidate: Any, file_name: str, line: int, report: ValidationReport) -> Optional[str]:
    if not isinstance(candidate, dict):
        _add_error(report, file_name, line, "candidate must be an object")
        return None
    missing = _missing_fields(candidate, CANDIDATE_FIELDS)
    if missing:
        _add_error(report, file_name, line, f"candidate missing fields: {', '.join(missing)}")
        return None
    if not _is_string(candidate.get("evidence_id")):
        _add_error(report, file_name, line, "candidate evidence_id must be a non-empty string")
        return None
    if candidate.get("evidence_type") not in EVIDENCE_TYPES:
        _add_error(report, file_name, line, "candidate evidence_type is invalid")
    if not _is_string(candidate.get("evidence_text")):
        _add_error(report, file_name, line, "candidate evidence_text must be a non-empty string")
    for name in ("page_no", "start_ms", "end_ms"):
        if not _is_optional_int(candidate.get(name)):
            _add_error(report, file_name, line, f"candidate {name} must be an integer or null")
    if not _is_int(candidate.get("rank")):
        _add_error(report, file_name, line, "candidate rank must be an integer")
    return candidate["evidence_id"]


def _validate_eval_row(
    row: Any,
    file_name: str,
    split: str,
    line: int,
    report: ValidationReport,
) -> bool:
    if not isinstance(row, dict):
        _add_error(report, file_name, line, "row must be an object")
        return False
    missing = _missing_fields(row, EVAL_FIELDS)
    if missing:
        _add_error(report, file_name, line, f"missing required fields: {', '.join(missing)}")
        return False
    _validate_common_fields(row, file_name, line, report)
    if not _is_string(row.get("eval_question_id")):
        _add_error(report, file_name, line, "eval_question_id must be a non-empty string")
    candidates = row.get("candidates")
    candidate_ids: set[str] = set()
    if not isinstance(candidates, list):
        _add_error(report, file_name, line, "candidates must be an array")
    else:
        if len(candidates) > 20:
            _add_error(report, file_name, line, "candidates must contain at most 20 items")
        for candidate in candidates:
            evidence_id = _validate_candidate(candidate, file_name, line, report)
            if evidence_id is not None:
                candidate_ids.add(evidence_id)
    gold_ids = row.get("gold_evidence_ids")
    if not isinstance(gold_ids, list) or any(not _is_string(item) for item in gold_ids):
        _add_error(report, file_name, line, "gold_evidence_ids must be an array of strings")
    else:
        missing_gold = sorted(set(gold_ids) - candidate_ids)
        if missing_gold:
            _add_error(report, file_name, line, "gold evidence must be inside candidates")
        # 3.3.3: 정답 근거는 답변 가능일 때만 채우고, 있으면 후보 안에 있으므로 gold_in_candidates = true
        if gold_ids and row.get("label") != "ANSWERABLE":
            _add_error(report, file_name, line, "gold evidence is only for ANSWERABLE questions")
        if _is_bool(row.get("gold_in_candidates")) and row.get("gold_in_candidates") != bool(gold_ids):
            _add_error(report, file_name, line, "gold_in_candidates must match gold_evidence_ids")
    if not _is_bool(row.get("gold_in_candidates")):
        _add_error(report, file_name, line, "gold_in_candidates must be boolean")
    if row.get("label_source") not in ("HUMAN", "LLM_HUMAN"):
        _add_error(report, file_name, line, "label_source is invalid")
    for name in ("label_reviewer1", "label_reviewer2"):
        if row.get(name) is not None and row.get(name) not in LABELS:
            _add_error(report, file_name, line, f"{name} is invalid")
    if row.get("source") not in EVAL_SOURCES:
        _add_error(report, file_name, line, "source is invalid")
    if row.get("question_source") not in EVAL_QUESTION_SOURCES:
        _add_error(report, file_name, line, "question_source is invalid")
    if row.get("split") != split:
        _add_error(report, file_name, line, f"split must be {split}")
    if _is_aihub_row(row):
        _add_error(report, file_name, line, "AI Hub rows are not allowed in validation or test")
    if split == "TEST":
        if row.get("label_source") != "HUMAN":
            _add_error(report, file_name, line, "test labels must be human-only")
        # design-changes 17: 1차 검수자는 모든 행, 2차 검수자는 표본(약 10%) 행만 채운다.
        # 2차 값이 있으면 위 반복문이 라벨 형식을 검사한다.
        if row.get("label_reviewer1") not in LABELS:
            _add_error(report, file_name, line, "test labels require a human reviewer")
    return True


def _distribution(rows: Sequence[dict[str, Any]], fields: Sequence[str]) -> dict[str, Any]:
    result: dict[str, Any] = {"questions": len(rows)}
    for name in fields:
        result[name] = dict(sorted(Counter(str(row[name]) for row in rows).items()))
    return result


def _validate_eval_files(
    source_dir: Path,
    report: ValidationReport,
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, set[str]],
    dict[str, dict[str, int]],
]:
    valid_rows: dict[str, list[dict[str, Any]]] = {"VALIDATION": [], "TEST": []}
    courses: dict[str, set[str]] = {"VALIDATION": set(), "TEST": set()}
    course_lines: dict[str, dict[str, int]] = {"VALIDATION": {}, "TEST": {}}
    report.has_test = (source_dir / TEST_FILE).exists()
    for split, file_name in (("VALIDATION", VALIDATION_FILE), ("TEST", TEST_FILE)):
        if split == "TEST" and not report.has_test:
            continue
        for line, row in _read_jsonl(source_dir / file_name, report):
            if _validate_eval_row(row, file_name, split, line, report) and isinstance(row, dict):
                valid_rows[split].append(row)
                if _is_string(row.get("course_id")):
                    courses[split].add(row["course_id"])
                    course_lines[split].setdefault(row["course_id"], line)
    return valid_rows, courses, course_lines


def _validate_eval_chunks(source_dir: Path, eval_courses: set[str], report: ValidationReport) -> None:
    meta_path = source_dir / EVAL_META_FILE
    if not meta_path.is_file():
        _add_error(report, EVAL_META_FILE, 0, "required file is missing")
    else:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            criteria = meta.get("match_criteria") if isinstance(meta, dict) else None
            invalid_criteria = not isinstance(criteria, dict) or any(
                criteria.get(key) != value for key, value in MATCH_CRITERIA.items()
            )
            if invalid_criteria:
                _add_error(report, EVAL_META_FILE, 0, "match criteria do not match the design values")
        except (OSError, UnicodeError, json.JSONDecodeError):
            _add_error(report, EVAL_META_FILE, 0, "invalid JSON file")

    seen_keys: set[str] = set()
    for line, row in _read_jsonl(source_dir / EVAL_CHUNKS_FILE, report):
        if not isinstance(row, dict):
            _add_error(report, EVAL_CHUNKS_FILE, line, "row must be an object")
            continue
        missing = _missing_fields(row, EVAL_CHUNK_FIELDS)
        if missing:
            _add_error(report, EVAL_CHUNKS_FILE, line, f"missing required fields: {', '.join(missing)}")
            continue
        if not all(_is_string(row.get(name)) for name in ("lecture_id", "source_key", "text")):
            _add_error(report, EVAL_CHUNKS_FILE, line, "lecture_id, source_key and text must be non-empty strings")
            continue
        if not _is_optional_int(row.get("page_no")) or not _is_int(row.get("chunk_index")):
            _add_error(report, EVAL_CHUNKS_FILE, line, "page_no and chunk_index have invalid types")
            continue
        chunk_key = row["source_key"]
        if chunk_key in seen_keys:
            _add_error(report, EVAL_CHUNKS_FILE, line, "source_key must be unique")
            continue
        seen_keys.add(chunk_key)
        course_id = row.get("course_id")
        if course_id is None:
            course_id = row["lecture_id"].rsplit("_", 1)[0]
        if not _is_string(course_id):
            _add_error(report, EVAL_CHUNKS_FILE, line, "course_id must be a non-empty string")
            continue
        if course_id not in eval_courses:
            _add_error(report, EVAL_CHUNKS_FILE, line, "course_id is not a validation or test course")
            continue
        report.eval_chunks.append(
            EvalSlideChunk(chunk_key=chunk_key, course_id=course_id, page_no=row["page_no"], text=row["text"])
        )


def validate_dataset(source_dir: Path) -> ValidationReport:
    """3.3.3 · 6.4.1에 따라 데이터셋 폴더를 검사한다."""
    source_dir = Path(source_dir).resolve()
    report = ValidationReport()
    train_rows: list[dict[str, Any]] = []
    train_courses: set[str] = set()
    train_course_lines: dict[str, int] = {}
    for line, row in _read_jsonl(source_dir / TRAIN_FILE, report):
        if _validate_train_row(row, line, report) and isinstance(row, dict):
            train_rows.append(row)
            if _is_string(row.get("course_id")):
                train_courses.add(row["course_id"])
                train_course_lines.setdefault(row["course_id"], line)
            report.contains_aihub = report.contains_aihub or _is_aihub_row(row)

    eval_rows, eval_courses, eval_course_lines = _validate_eval_files(source_dir, report)
    courses_by_split = {
        "TRAIN": train_courses,
        "VALIDATION": eval_courses["VALIDATION"],
        "TEST": eval_courses["TEST"],
    }
    course_lines = {
        "TRAIN": train_course_lines,
        "VALIDATION": eval_course_lines["VALIDATION"],
        "TEST": eval_course_lines["TEST"],
    }
    split_files = {"TRAIN": TRAIN_FILE, "VALIDATION": VALIDATION_FILE, "TEST": TEST_FILE}
    for split, courses in courses_by_split.items():
        for other_split, other_courses in courses_by_split.items():
            if split >= other_split:
                continue
            for course in sorted(courses & other_courses):
                _add_error(
                    report,
                    split_files[other_split],
                    course_lines[other_split][course],
                    "course appears in more than one split",
                )

    all_eval_courses = eval_courses["VALIDATION"] | eval_courses["TEST"]
    _validate_eval_chunks(source_dir, all_eval_courses, report)

    unique_train: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in train_rows:
        key = (str(row.get("course_id")), str(row.get("lecture_id")), str(row.get("question_text")))
        unique_train.setdefault(key, row)
    train_questions = list(unique_train.values())
    report.statistics = {
        "TRAIN": {
            **_distribution(train_questions, ("label", "source", "question_source")),
            "pairs": len(train_rows),
        },
        "VALIDATION": _distribution(eval_rows["VALIDATION"], ("label", "source", "question_source")),
    }
    eval_splits = ("VALIDATION", "TEST") if report.has_test else ("VALIDATION",)
    if report.has_test:
        report.statistics["TEST"] = _distribution(eval_rows["TEST"], ("label", "source", "question_source"))
    else:
        del courses_by_split["TEST"]
    report.courses_by_split = {split: sorted(courses) for split, courses in courses_by_split.items()}
    for split in eval_splits:
        answerable = [row for row in eval_rows[split] if row.get("label") == "ANSWERABLE"]
        hits = sum(row.get("gold_in_candidates") is True for row in answerable)
        report.gold_in_candidates_rate[split] = hits / len(answerable) if answerable else 0.0

    hashed_files = (VALIDATION_FILE, TEST_FILE) if report.has_test else (VALIDATION_FILE,)
    if not report.errors:
        for file_name in hashed_files:
            try:
                report.content_hashes[file_name] = _content_hash(source_dir / file_name)
            except (OSError, UnicodeError, json.JSONDecodeError):
                _add_error(report, file_name, 0, "file cannot be read")
    report.eval_chunks_hash = _chunks_hash(report.eval_chunks)
    return report


def _version_number(value: str, prefix: str) -> int:
    match = re.fullmatch(re.escape(prefix) + r"(\d+)", value)
    return int(match.group(1)) if match else 0


def _next_version(values: Iterable[str], prefix: str) -> str:
    number = max((_version_number(value, prefix) for value in values), default=0) + 1
    return f"{prefix}{number}"


def _existing_file_hash(storage_uri: str, file_name: str, datasets_root: Path) -> Optional[str]:
    try:
        path = Path(storage_uri).resolve()
        path.relative_to(datasets_root.resolve())
        file_path = (path / file_name).resolve()
        file_path.relative_to(path)
    except (OSError, ValueError):
        return None
    if not file_path.is_file():
        return None
    try:
        return _content_hash(file_path)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _reused_file_version(
    session: Session,
    file_name: str,
    content_hash: str,
    version_attribute: str,
    datasets_root: Path,
) -> Optional[str]:
    datasets = session.scalars(select(RegDataset).order_by(RegDataset.created_at.desc())).all()
    for dataset in datasets:
        if getattr(dataset, version_attribute) is None:
            continue
        if _existing_file_hash(dataset.storage_uri, file_name, datasets_root) == content_hash:
            return str(getattr(dataset, version_attribute))
    return None


def _existing_eval_hash(session: Session, version: str) -> str:
    rows = session.scalars(
        select(RegEvalSlideChunk)
        .where(RegEvalSlideChunk.eval_slide_version == version)
        .order_by(RegEvalSlideChunk.chunk_key)
    ).all()
    chunks = [
        EvalSlideChunk(chunk_key=row.chunk_key, course_id=row.course_id, page_no=row.page_no, text=row.text)
        for row in rows
    ]
    return _chunks_hash(chunks)


def build_eval_slide_chunks(
    dataset_version: str,
    *,
    session: Optional[Session] = None,
    chunks: Optional[Sequence[EvalSlideChunk]] = None,
) -> str:
    """평가용 교안 조각을 재사용하거나 새 es-vN으로 세션에 추가한다(커밋은 호출자가 한다)."""
    own_session = session is None
    if session is None:
        from app.db import get_sessionmaker

        session = get_sessionmaker()()
    try:
        selected_chunks = list(chunks) if chunks is not None else None
        if selected_chunks is None:
            dataset_dir = get_settings().data_root / "datasets" / dataset_version
            report = validate_dataset(dataset_dir)
            if report.errors:
                raise ValueError("eval slide chunks are invalid")
            selected_chunks = report.eval_chunks
        incoming_hash = _chunks_hash(selected_chunks)
        versions = list(session.scalars(select(RegEvalSlideChunk.eval_slide_version).distinct()))
        for version in versions:
            if _existing_eval_hash(session, version) == incoming_hash:
                return version
        version = _next_version(versions, "es-v")
        session.add_all([
            RegEvalSlideChunk(
                eval_slide_version=version,
                chunk_key=chunk.chunk_key,
                course_id=chunk.course_id,
                page_no=chunk.page_no,
                text=chunk.text,
            )
            for chunk in selected_chunks
        ])
        if own_session:
            session.commit()
        return version
    finally:
        if own_session:
            session.close()


def _copy_dataset_files(source_dir: Path, destination: Path) -> None:
    for file_name in DATASET_FILES:
        if file_name in OPTIONAL_FILES and not (source_dir / file_name).exists():
            continue
        source = (source_dir / file_name).resolve()
        source.relative_to(source_dir)
        if not source.is_file():
            raise FileNotFoundError(file_name)
        shutil.copy2(source, destination / file_name)


def register_validated_dataset(
    session: Session,
    source_dir: Path,
    report: ValidationReport,
    script_version: str,
    retrieval_config_version: str,
    change_note: str,
    *,
    dataset_version: Optional[str] = None,
    parent_version: Optional[str] = None,
    on_create: Optional[Callable[[Session], None]] = None,
) -> RegistrationResult:
    """검증된 파일을 임시 폴더와 DB에 등록한 뒤 최종 폴더로 원자적으로 옮긴다.

    병합(7.4.5)은 새 버전 번호 · 기준 버전을 정해서 넘기고, on_create로 같은 트랜잭션에 병합 요청 행을 더한다.
    """
    source_dir = source_dir.resolve()
    data_root = get_settings().data_root.resolve()
    datasets_root = (data_root / "datasets").resolve()
    datasets_root.mkdir(parents=True, exist_ok=True)
    existing_datasets = session.scalars(select(RegDataset).order_by(RegDataset.created_at.desc())).all()
    if dataset_version is None:
        dataset_version = _next_version((row.dataset_version for row in existing_datasets), "ds-v")
    validation_version = _reused_file_version(
        session,
        VALIDATION_FILE,
        report.content_hashes[VALIDATION_FILE],
        "validation_set_version",
        datasets_root,
    )
    if validation_version is None:
        validation_version = _next_version(
            (row.validation_set_version for row in existing_datasets),
            "val-v",
        )
    test_version: Optional[str] = None
    if report.has_test:
        test_version = _reused_file_version(
            session,
            TEST_FILE,
            report.content_hashes[TEST_FILE],
            "test_set_version",
            datasets_root,
        )
        if test_version is None:
            test_version = _next_version(
                (row.test_set_version for row in existing_datasets if row.test_set_version),
                "test-v",
            )

    prior_eval_versions = set(session.scalars(select(RegEvalSlideChunk.eval_slide_version).distinct()))
    new_test_version = test_version is not None and session.get(RegTestSet, test_version) is None
    if parent_version is None:
        parent_version = existing_datasets[0].dataset_version if existing_datasets else None
    final_dir = datasets_root / dataset_version
    temp_dir = Path(tempfile.mkdtemp(prefix=f".{dataset_version}-", dir=str(datasets_root)))
    committed = False
    new_eval_version = False
    try:
        eval_slide_version = build_eval_slide_chunks(dataset_version, session=session, chunks=report.eval_chunks)
        new_eval_version = eval_slide_version not in prior_eval_versions
        _copy_dataset_files(source_dir, temp_dir)
        if new_test_version:
            session.add(RegTestSet(test_set_version=test_version))
            session.flush()
        session.add(
            RegDataset(
                dataset_version=dataset_version,
                parent_version=parent_version,
                status="READY",
                contains_aihub=report.contains_aihub,
                statistics=report.statistics,
                courses_by_split=report.courses_by_split,
                gold_in_candidates_rate=report.gold_in_candidates_rate,
                script_version=script_version,
                retrieval_config_version=retrieval_config_version,
                validation_set_version=validation_version,
                test_set_version=test_version,
                eval_slide_version=eval_slide_version,
                storage_uri=str(final_dir),
                change_note=change_note,
            )
        )
        if on_create is not None:
            session.flush()
            on_create(session)
        session.commit()
        committed = True
        temp_dir.rename(final_dir)
    except Exception:
        session.rollback()
        if committed:
            try:
                # on_create가 남긴 병합 요청이 새 버전을 가리키므로 먼저 지운다(FK)
                session.execute(delete(RegMergeRequest).where(RegMergeRequest.result_version == dataset_version))
                session.execute(delete(RegDataset).where(RegDataset.dataset_version == dataset_version))
                if new_eval_version:
                    session.execute(
                        delete(RegEvalSlideChunk).where(
                            RegEvalSlideChunk.eval_slide_version == eval_slide_version
                        )
                    )
                if new_test_version:
                    session.execute(delete(RegTestSet).where(RegTestSet.test_set_version == test_version))
                session.commit()
            except Exception:
                session.rollback()
        raise
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir)

    return RegistrationResult(
        dataset_version=dataset_version,
        validation_set_version=validation_version,
        test_set_version=test_version,
        eval_slide_version=eval_slide_version,
        contains_aihub=report.contains_aihub,
        storage_uri=str(final_dir),
        statistics=report.statistics,
        courses_by_split=report.courses_by_split,
        gold_in_candidates_rate=report.gold_in_candidates_rate,
    )


# ---- 7.4.5 검수 라벨 병합 (T-03, 6.4.3, design-changes 21번) ------------------------------------

MASK = "[MASK]"
# 전화번호 · 이메일 · 학번 형태 숫자열(연도로 시작하는 8~10자리). 백엔드 1차 마스킹과 같은 종류(6.4.3 1번)
PII_PATTERNS = (
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"(?<!\d)0\d{1,2}[-. ]?\d{3,4}[-. ]?\d{4}(?!\d)"),
    re.compile(r"(?<!\d)(?:19|20)\d{6,8}(?!\d)"),
)
MERGE_ITEM_FIELDS = ("question_text", "evidence_id", "evidence_type", "evidence_text", "page_no", "start_ms",
                     "end_ms", "course_id", "label", "event_type")
FEEDBACK_NULLABLE_FIELDS = ("lecture_id", "question_type")
GEN_METHOD_BY_LABEL = {"ANSWERABLE": "ANSWERABLE", "INSUFFICIENT_EVIDENCE": "OUT_OF_SCOPE", "OPINION": "OPINION"}
_HANGUL = re.compile(r"[가-힣]")
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


@dataclass
class MergeResult:
    dataset_version: str
    added: int = 0
    excluded_overlap: int = 0
    masked: int = 0
    skipped: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"dataset_version": self.dataset_version, "added": self.added,
                "excluded_overlap": self.excluded_overlap, "masked": self.masked, "skipped": self.skipped}


class MergeItemError(ValueError):
    """병합 항목 형식 오류(601). index는 items 안의 위치."""

    def __init__(self, index: int, reason: str):
        super().__init__(f"items[{index}]: {reason}")
        self.index = index
        self.reason = reason


def mask_pii(text: str) -> tuple[str, int]:
    """질문 · 근거 문자열의 개인정보를 [MASK]로 가린다. (가린 문자열, 가린 개수)."""
    count = 0
    for pattern in PII_PATTERNS:
        text, n = pattern.subn(MASK, text)
        count += n
    return text, count


def _check_merge_item(index: int, item: Any) -> None:
    if not isinstance(item, dict):
        raise MergeItemError(index, "item must be an object")
    missing = _missing_fields(item, MERGE_ITEM_FIELDS)
    if missing:
        raise MergeItemError(index, f"missing required fields: {', '.join(missing)}")
    for name in ("question_text", "evidence_id", "evidence_text", "course_id", "event_type"):
        if not _is_string(item.get(name)):
            raise MergeItemError(index, f"{name} must be a non-empty string")
    if item.get("evidence_type") not in EVIDENCE_TYPES:
        raise MergeItemError(index, "evidence_type is invalid")
    if item.get("label") not in LABELS:
        raise MergeItemError(index, "label is invalid")
    for name in ("page_no", "start_ms", "end_ms"):
        if not _is_optional_int(item.get(name)):
            raise MergeItemError(index, f"{name} must be an integer or null")


class _OverlapIndex:
    """평가용 텍스트의 5단어 묶음을 한 번만 모아 둔다. 비율 계산은 retrieval.overlap.overlap_ratio와 같다."""

    def __init__(self, texts: Iterable[str]):
        from retrieval.overlap import ngrams, normalize

        self._ngrams, self._normalize = ngrams, normalize
        self.grams: set = set()
        self.whole: set = set()
        for text in texts:
            self.grams |= ngrams(text)
            self.whole.add(normalize(text))

    def ratio(self, target: str) -> float:
        grams = self._ngrams(target)
        if not grams:
            norm = self._normalize(target)
            return 1.0 if norm and norm in self.whole else 0.0
        return len(grams & self.grams) / len(grams)


def _eval_references(session: Session, base: RegDataset) -> tuple[list[str], list[str]]:
    """(평가용 근거 텍스트: 교안 조각 + 검증 · 시험셋 후보, 검증 · 시험셋 질문)."""
    evidence = list(session.scalars(
        select(RegEvalSlideChunk.text).where(RegEvalSlideChunk.eval_slide_version == base.eval_slide_version)))
    questions: list[str] = []
    for file_name in (VALIDATION_FILE, TEST_FILE):
        path = Path(base.storage_uri) / file_name
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8") as source:
            for line in source:
                if not line.strip():
                    continue
                row = json.loads(line)
                questions.append(row.get("question_text") or "")
                evidence.extend(c.get("evidence_text") or "" for c in row.get("candidates") or [])
    return evidence, questions


def _lang(text: str) -> str:
    return "ko" if _HANGUL.search(text) else "en"


def _feedback_row(item: dict, course_id: str, dataset_version: str) -> dict[str, Any]:
    label = item["label"]
    return {
        "pair_id": f"fb-{uuid.uuid4().hex}",
        "course_id": course_id,
        "lecture_id": None,
        "question_text": item["question_text"],
        "evidence_text": item["evidence_text"],
        "evidence_type": item["evidence_type"],
        "evidence_id": f"fb-{uuid.uuid4().hex}",
        "page_no": item.get("page_no"),
        "start_ms": item.get("start_ms"),
        "end_ms": item.get("end_ms"),
        "label": label,
        "target": 1 if label == "ANSWERABLE" else 0,
        "label_source": "HUMAN",
        "label_reviewer1": label,
        "label_reviewer2": label,
        "source": "FEEDBACK",
        "question_source": "FEEDBACK",
        "gen_method": GEN_METHOD_BY_LABEL[label],
        "is_hard_negative": False,
        "contains_aihub": False,
        "split": "TRAIN",
        "dataset_version": dataset_version,
        "question_lang": _lang(item["question_text"]),
        "evidence_lang": _lang(item["evidence_text"]),
        "question_type": None,
        "has_english_term": bool(_LATIN_WORD.search(item["question_text"])),
    }


def merge_labels(base_version: str, items: list[dict], request_id: str, *, session: Session,
                 description: Optional[str] = None) -> MergeResult:
    """검수 라벨을 기준 버전의 학습셋에만 더해 새 버전을 만든다(6.4.3). 같은 request_id면 앞선 결과.

    ① 2차 마스킹: 새로 가린 것이 있으면 그 행을 뺀다(masked) ② 평가용 강의 겹침 제외(excluded_overlap)
    ③ 중복 · 라벨 충돌(skipped) ④ evidence_id · course_id를 학습 전용 ID로(대응표 미보관).
    더할 행이 없으면 새 버전을 만들지 않고 기준 버전을 돌려준다. 항목 형식 오류는 MergeItemError(601).
    """
    previous = session.get(RegMergeRequest, request_id)
    if previous is not None:
        return MergeResult(previous.result_version or previous.base_version, previous.added,
                           previous.excluded_overlap, previous.masked, previous.skipped)
    base = session.get(RegDataset, base_version)
    if base is None:
        raise LookupError(base_version)
    for index, item in enumerate(items):
        _check_merge_item(index, item)

    result = MergeResult(base_version)
    evidence_refs, question_refs = _eval_references(session, base)
    evidence_index, question_index = _OverlapIndex(evidence_refs), _OverlapIndex(question_refs)
    threshold = MATCH_CRITERIA["chunk_match_ratio"]
    kept: list[dict] = []
    for item in items:
        if mask_pii(item["question_text"])[1] or mask_pii(item["evidence_text"])[1]:
            result.masked += 1
        elif (evidence_index.ratio(item["evidence_text"]) >= threshold
              or question_index.ratio(item["question_text"]) >= threshold):
            result.excluded_overlap += 1
        else:
            kept.append(item)

    from retrieval.overlap import normalize

    # 기준 학습셋에 이미 있는 질문 · 근거 쌍(앞선 병합 포함)은 라벨이 같든 다르든 더하지 않는다
    existing: set[tuple[str, str]] = set()
    with (Path(base.storage_uri).resolve() / TRAIN_FILE).open(encoding="utf-8") as train_file:
        for line in train_file:
            if line.strip():
                row = json.loads(line)
                existing.add((normalize(row["question_text"]), normalize(row["evidence_text"])))
    groups: dict[tuple[str, str], list[dict]] = {}
    for item in kept:
        groups.setdefault((normalize(item["question_text"]), normalize(item["evidence_text"])), []).append(item)
    unique = []
    for key, group in groups.items():
        if key in existing:
            result.skipped += len(group)
        elif len({item["label"] for item in group}) == 1:
            unique.append(group[0])
            result.skipped += len(group) - 1
        else:
            result.skipped += len(group)

    datasets_root = (get_settings().data_root / "datasets").resolve()
    if unique:
        versions = session.scalars(select(RegDataset.dataset_version)).all()
        new_version = _next_version(versions, "ds-v")
        course_ids: dict[str, str] = {}
        rows = [_feedback_row(item, course_ids.setdefault(item["course_id"], f"fb-{uuid.uuid4().hex[:12]}"),
                              new_version) for item in unique]
        datasets_root.mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix=f".merge-{new_version}-", dir=str(datasets_root)))
        try:
            _copy_dataset_files(Path(base.storage_uri).resolve(), work_dir)
            with (work_dir / TRAIN_FILE).open("a", encoding="utf-8") as train_file:
                for row in rows:
                    train_file.write(json.dumps(row, ensure_ascii=False) + "\n")
            report = validate_dataset(work_dir)
            if report.errors:
                raise RuntimeError(f"merged dataset is invalid: {report.errors[0].as_dict()}")
            result.dataset_version = new_version
            result.added = len(rows)

            def add_request(row_session: Session) -> None:
                row_session.add(RegMergeRequest(request_id=request_id, base_version=base_version,
                                                result_version=new_version, added=result.added,
                                                excluded_overlap=result.excluded_overlap, masked=result.masked,
                                                skipped=result.skipped))

            register_validated_dataset(session, work_dir, report, base.script_version,
                                       base.retrieval_config_version,
                                       description or f"reviewed labels merged ({request_id})",
                                       dataset_version=new_version, parent_version=base_version,
                                       on_create=add_request)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
    else:
        session.add(RegMergeRequest(request_id=request_id, base_version=base_version, result_version=None,
                                    added=0, excluded_overlap=result.excluded_overlap, masked=result.masked,
                                    skipped=result.skipped))
        session.commit()
    return result
