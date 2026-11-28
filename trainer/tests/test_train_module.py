"""학습 모듈(T-05 · T-06): 쌍 구성 · 질문 단위 AUC · 학습 흐름(조기 종료 · 시드 선택 · 저장 · 중단)."""

import json

import pytest
from train_fakes import FakeBackend, train_row, write_dataset

from modules.train import DEFAULT_CONFIG, build_eval_questions, build_pairs, config_errors, merge_config, train
from modules.train.metrics import question_level, roc_auc
from modules.train.pairs import read_jsonl


class Stop(Exception):
    pass


def small_config(**override) -> dict:
    return merge_config({}, dict({"epochs": 4, "seeds": [42, 43]}, **override))


# ---- 쌍 구성 ------------------------------------------------------------------------


@pytest.mark.parametrize(("hard_negatives", "kept", "pos_weight"), [(1, 1, 3 / 3), (2, 2, 4 / 3), (3, 3, 5 / 3)])
def test_build_pairs_keeps_hard_negatives_by_rank(tmp_path, hard_negatives, kept, pos_weight):
    rows = read_jsonl(write_dataset(tmp_path) / "train.jsonl")
    result = build_pairs(rows, hard_negatives)
    assert result.counts["hard_negatives_kept"] == kept
    assert result.counts["hard_negatives_dropped"] == 3 - kept
    assert result.counts["positives"] == 3
    assert result.pos_weight == pytest.approx(pos_weight)


def test_build_pairs_rank_order_not_file_order():
    rows = [train_row("a:hn2", 0, True), train_row("a:hn1", 0, True), train_row("a", 1)]
    pairs = build_pairs(rows, 1).pairs
    assert [p.evidence for p in pairs] == ["e a:hn1", "e a"]


def test_build_pairs_needs_both_classes():
    with pytest.raises(ValueError):
        build_pairs([train_row("a", 1)], 2)


def test_eval_questions_drop_answerable_without_gold(tmp_path):
    questions = build_eval_questions(read_jsonl(write_dataset(tmp_path) / "validation.jsonl"))
    assert [q.target for q in questions] == [1, 1, 0, 0]
    assert all(len(q.evidences) == 3 for q in questions)


# ---- 지표 · 설정 ----------------------------------------------------------------------


def test_roc_auc_matches_known_values():
    assert roc_auc([1, 0], [0.9, 0.1]) == 1.0
    assert roc_auc([1, 0], [0.1, 0.9]) == 0.0
    assert roc_auc([1, 0, 1, 0], [0.5, 0.5, 0.5, 0.5]) == 0.5
    assert roc_auc([1, 1, 0, 0], [0.8, 0.4, 0.6, 0.2]) == pytest.approx(0.75)
    assert roc_auc([1, 1], [0.1, 0.2]) is None


def test_question_level_uses_max_candidate():
    result = question_level([[0.1, 3.0], [0.5, 0.2]], [1, 0])
    assert result["valid_auc"] == 1.0
    assert result["questions"] == 2


def test_default_config_is_valid_and_ranges_rejected():
    assert config_errors(DEFAULT_CONFIG) == []
    errors = config_errors({"learning_rate": 1e-3, "epochs": 0, "hard_negatives": 4, "batch_size": 12,
                            "seeds": [], "pos_weight": "x", "nope": 1, "mixed_precision": 1})
    keys = {e.split(":")[0] for e in errors}
    assert keys == {"learning_rate", "epochs", "hard_negatives", "batch_size", "seeds", "pos_weight", "nope",
                    "mixed_precision"}
    assert config_errors({"learning_rate": 1e-4, "epochs": 10, "hard_negatives": 1, "batch_size": 8}) == []


# ---- 학습 흐름 ------------------------------------------------------------------------


def test_train_early_stops_and_keeps_best_seed(tmp_path):
    dataset = write_dataset(tmp_path / "ds")
    backend = FakeBackend(schedule={42: [0.0, 1.0, 0.0, 1.0], 43: [0.0, 0.0, 1.0]})
    reports = []
    info = train(small_config(), "ds-v1", dataset_dir=dataset, output_dir=tmp_path / "out", backend=backend,
                 report=lambda **f: reports.append(f))

    # 시드 42: 1(0.5) → 2(1.0) → 3(0.5, 개선 없음) 에서 멈춤. 시드 43: 1(0.5) → 2(0.5) 에서 멈춤
    assert [len(r.curve) for r in info.seeds] == [3, 2]
    assert info.seed == 42 and info.best_epoch == 2 and info.valid_auc == 1.0
    assert [p["epoch"] for p in info.curve] == [1, 2, 3]
    assert set(info.curve[0]) == {"seed", "epoch", "train_loss", "valid_loss", "valid_auc"}
    assert info.config["seed"] == 42 and info.config["pos_weight"] == pytest.approx(4 / 3, abs=1e-4)
    assert sorted(backend.closed) == [42, 43]

    # 최고 시드의 최고 에폭만 checkpoint/에 남고 시드 폴더는 지운다
    out = tmp_path / "out"
    assert sorted(p.name for p in out.iterdir()) == ["checkpoint"]
    assert json.loads((out / "checkpoint" / "weights.json").read_text()) == {"seed": 42, "epoch": 2}
    meta = json.loads((out / "checkpoint" / "train_meta.json").read_text(encoding="utf-8"))
    assert meta["dataset_version"] == "ds-v1" and meta["valid_auc_mean"] == pytest.approx(0.75)

    progress = [r["progress"] for r in reports if "progress" in r]
    assert progress == sorted(progress) and max(progress) <= 0.99


def test_patience_zero_runs_all_epochs(tmp_path):
    backend = FakeBackend(schedule={42: [1.0, 0.0, 0.0]})
    info = train(small_config(epochs=3, patience=0, seeds=[42]), "ds-v1", dataset_dir=write_dataset(tmp_path / "ds"),
                 output_dir=tmp_path / "out", backend=backend)
    assert len(info.curve) == 3 and info.best_epoch == 1


def test_fixed_pos_weight_overrides_auto(tmp_path):
    backend = FakeBackend()
    info = train(small_config(pos_weight=2.5, seeds=[42], epochs=1), "ds-v1",
                 dataset_dir=write_dataset(tmp_path / "ds"), output_dir=tmp_path / "out", backend=backend)
    assert backend.runs[0].pos_weight == 2.5 and info.config["pos_weight"] == 2.5


def test_cancel_stops_and_closes_run(tmp_path):
    backend = FakeBackend(batches=5)
    calls = {"n": 0}

    def check_cancel():
        calls["n"] += 1
        if calls["n"] > 3:
            raise Stop()

    with pytest.raises(Stop):
        train(small_config(), "ds-v1", dataset_dir=write_dataset(tmp_path / "ds"), output_dir=tmp_path / "out",
              backend=backend, check_cancel=check_cancel)
    assert backend.closed == [42]


def test_validation_without_both_classes_fails(tmp_path):
    dataset = write_dataset(tmp_path / "ds")
    rows = [r for r in read_jsonl(dataset / "validation.jsonl") if r["label"] == "ANSWERABLE"]
    (dataset / "validation.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    with pytest.raises(ValueError):
        train(small_config(), "ds-v1", dataset_dir=dataset, output_dir=tmp_path / "out", backend=FakeBackend())
