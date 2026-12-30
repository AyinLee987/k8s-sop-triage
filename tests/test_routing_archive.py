"""Public double grades and synthetic replays, with no dependence on archived text."""

import json
from collections import Counter
from pathlib import Path

import pytest

from scripts import routing_archive as a

REC = [[a.TARGET], "secondary", "network"]
CART = [["cartservice"], "primary", "cpu"]


@pytest.mark.parametrize(
    ("roots", "expected"),
    [
        (None, None),
        ([], None),
        ([CART], None),
        ([CART, REC], "network"),
        ([CART, [[a.TARGET], "primary", "app"]], "app"),
        ([[[a.TARGET], "primary", "unknown"]], None),
        ([[[a.TARGET, "cartservice"], "primary", "network"]], None),
        ([REC, REC], None),
        ([REC, [[a.TARGET], "secondary", "unknown"]], None),
        ([REC, [[a.TARGET, "cartservice"], "secondary", "app"]], None),
    ],
)
def test_direction_requires_a_single_unambiguous_recommendation_entry(roots, expected):
    assert a.side(roots) == expected


def test_index_keeps_each_distinct_draft_and_uses_only_its_own_two_votes():
    idx = a.index()
    assert Counter(k[:3] for k in idx) == {"316": 34, "318": 18}
    assert all(row["signal"] is None for k, row in idx.items() if k.startswith("316-"))
    assert sum(row["signal"] is not None for row in idx.values()) == 15
    assert (
        sum(
            row["signal"] is not None
            and row["side"] is not None
            and row["side"] != row["signal"]
            for row in idx.values()
        )
        == 5
    )
    for era, study, _ in a.STUDIES:
        data = a.h.get(study.DOC)["data"]
        votes = {
            tuple(job): data["grades"][j]["marks"]["success"]
            for j, job in data["jobs"].items()
        }
        for label in data["labels"]:
            case, arm, copy = label["job"]
            item = idx[f"{era}-{case}-{arm}-{copy}"]
            assert item["truth"] == study.audit.fx.CASES[case]
            assert item["passed"] is all(votes[case, arm, copy, i] for i in (1, 2))


def test_visible_notes_must_match_the_original_digest_sequence(monkeypatch):
    lines = ["第一条", "同一条", "同一条"]
    notes = [{"digest": a.h.digest(t)} for t in lines]
    lock = {"observations": {"H01": {"cues": {"notes": notes}}}}
    monkeypatch.setattr(
        a.jitter.audit, "receipt", lambda _: [{"case": "H01", "seats": {"A": "abc"}}]
    )
    with monkeypatch.context() as mock:
        mock.setattr(Path, "exists", lambda _: True)
        mock.setattr(
            Path,
            "read_text",
            lambda _, encoding: "\n".join(json.dumps({"note": t}) for t in lines),
        )
        assert a._notes(Path("fixture"), lock) == {"H01": lines}
        lines.reverse()
        with pytest.raises(ValueError):
            a._notes(Path("fixture"), lock)
        lines.reverse()
        lines.pop()
        with pytest.raises(ValueError):
            a._notes(Path("fixture"), lock)


@pytest.fixture
def replay(monkeypatch):
    # Simulate sessions in memory. Keep the two original grading encoders.
    releases = []
    answers = {}
    notes = {k: [f"模拟进度{k}"] for k in a.jitter.CASES}
    monkeypatch.setattr(a, "_notes", lambda folder, lock: notes)
    for era, study, count in a.STUDIES:
        originals = [(case, "original", 1) for case in study.trial.CASES]
        revisions = [
            (case, arm, i)
            for case in study.trial.CASES
            for arm in study.trial.ARMS
            for i in (1, 2)
        ]
        reports = {
            job: f"合成答卷 {i}\n"
            for i, job in enumerate((originals + revisions)[:count])
        }
        answers[era] = reports
        stage = study.trial.grades(reports)
        data = {
            "reviews": {"synthetic": "sealed"},
            "jobs": stage.jobs,
            "grade_digest": a.h.digest(stage.seal()),
        }
        releases.append((era, study, {}, data, {k: None for k in reports}))

        def review(root, lock, *, run, records=reports):
            assert run is False
            return {"synthetic": "sealed"}, records

        monkeypatch.setattr(study.trial, "review", review)
    monkeypatch.setattr(a, "_releases", lambda: iter(releases))
    return releases, answers


def test_replay_preserves_text_and_limits_notes_to_the_new_originals(replay):
    result = a.recover("fixture")
    assert len(result) == 52
    for key, row in result.items():
        era, case, arm, _ = key.split("-")
        assert row["report"].endswith("\n")
        eligible = era == "318" and arm == "original"
        assert row["notes"] == ([f"模拟进度{case}"] if eligible else [])


@pytest.mark.parametrize("change", ["reviews", "report", "label", "missing"])
def test_reject_modified_archive_even_if_structured_claims_are_unchanged(
    replay, change
):
    releases, reports = replay
    era, _, _, data, labels = releases[0]
    first = ("H01", "original", 1)
    if change == "reviews":
        data["reviews"].clear()
    elif change == "report":
        reports[era][first] += "正文变更"
    elif change == "label":
        labels[first] = [REC]
    else:
        reports[era].pop(first)
    with pytest.raises(ValueError):
        a.recover("fixture")
