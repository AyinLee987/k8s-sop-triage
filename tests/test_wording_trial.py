"""Closed-set claim judging compares statements only and never handles benchmark grades."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import wording_trial as trial
from triage.holmes_io import read_response
from triage.reviewer import digest

FIXTURE = Path(__file__).parent / "fixtures" / "wording_decisions.json"


def _record(seed, before, after):
    readers = []
    for plan in trial._plan(seed):
        marks = [("unproven" if side is None else (before, after)[side]) for _, side in plan]
        readers.append({"digest": digest(trial._render(plan)), "marks": marks})
    return {"seed": seed, "readers": readers}


def test_same_facts_one_version_per_reader_and_balanced_contrast():
    controls = trial.wording_controls.controls()
    for i in range(32):
        a, b = trial._plan(f"{i:032x}")
        assert set(a).intersection(b) == {(k, None) for k in controls}
        for seq in (a, b):
            assert len({k for k, _ in seq}) == len(seq) == 14
            assert Counter(side for _, side in seq) == {None: 8, 0: 3, 1: 3}
            assert set(dict(seq)) == set(trial.wording_claims.CLAIMS) | set(controls)
            for group in trial.PAIRS:
                assert {dict(seq)[k] for k in group} == {0, 1}
        for name, version in a:
            if version is not None:
                assert (name, 1 - version) in b
                (shown,) = trial._render([(name, version)])["items"]
                (other,) = trial._render([(name, 1 - version)])["items"]
                assert shown["evidence"] == other["evidence"]
                assert shown["claim"] != other["claim"]


def test_no_model_strings_or_labels_in_the_reader_files(tmp_path, monkeypatch):
    monkeypatch.setattr(trial.wording_claims, "verify", lambda batch: 6)
    trial.prepare("private-batch-text", tmp_path / "out")
    for i in (1, 2):
        packet = read_response(tmp_path / f"out/reader{i}.json")
        assert set(packet) == {"task", "items"}
        for item in packet["items"]:
            assert set(item) == {"evidence", "claim"}
            for forbidden in (
                *trial.LABELS,
                "private-batch-text",
                "ticket",
                "FL",
                "prompt",
                "role",
                "root_causes",
            ):
                assert forbidden not in json.dumps(item, ensure_ascii=False)


def test_no_packets_if_evidence_revalidation_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(trial.wording_claims, "verify", lambda batch: 5)
    with pytest.raises(ValueError):
        trial.prepare("unused", tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("before", "after", "key"),
    [
        ("supported", "unproven", "lost"),
        ("contradicted", "supported", "gained"),
        ("supported", "supported", "kept_supported"),
        ("contradicted", "unproven", "kept_unsupported"),
    ],
)
def test_calibration_items_never_enter_the_six_pairs(before, after, key):
    result = trial.evaluate(_record("9" * 32, before, after))
    assert result["paired_propositions"] == result[key] == 6
    assert result["control_hits"] == [2, 2]
    assert "pass" not in result


@pytest.mark.parametrize("kind", ["order", "missing", "empty", "bad_mark", "digest", "seed", "prompt"])
def test_no_partial_reader_matching_or_accepting_other_questions(kind, monkeypatch):
    row = deepcopy(read_response(FIXTURE)["trials"][0])
    reader = row["readers"][0]
    if kind == "order":
        row["readers"].reverse()
    elif kind == "missing":
        reader["marks"].pop()
    elif kind == "empty":
        row["readers"] = []
    elif kind == "bad_mark":
        reader["marks"][0] = True
    elif kind == "digest":
        reader["digest"] = ""
    elif kind == "seed":
        row["seed"] = "x"
    else:
        monkeypatch.setattr(trial, "TASK", trial.TASK + " ")
    with pytest.raises(ValueError):
        trial.evaluate(row)


def test_replay_the_two_separate_pairs_of_readers():
    rows = read_response(FIXTURE)["trials"]
    assert len({row["seed"] for row in rows}) == len(rows) == 2
    for row in rows:
        result = trial.evaluate(row)
        assert result["control_hits"] == [8, 8]
        assert result["gained"] == 6 and result["lost"] == 0
        assert result["labels"]["median"] == ["contradicted", "supported"]
        assert sum(v == ["unproven", "supported"] for v in result["labels"].values()) == 5
