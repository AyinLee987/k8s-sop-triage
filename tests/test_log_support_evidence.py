"""Equal transcripts can require different labels. Never infer missing coverage from a correct answer."""

import pytest

from scripts import log_support_evidence as lab


def test_pair_mask_keeps_answer_and_suppresses_only_the_ambiguous_coverage():
    rows = [("same", False, ("a",), False), ("other", False, ("a", "b"), False), ("same", True, ("a",), True)]
    both = {"answer": True, "coverage": True}
    partial = {"answer": True, "coverage": False}
    assert lab.scoring_mask(rows) == [partial, both, partial]
    assert lab.scoring_mask(iter(rows)) == lab.scoring_mask(rows)
    assert lab.collisions(iter(rows)) == lab.collisions(rows)
    assert lab.scoring_mask(rows, known_clock=True) == [both] * 3
    assert lab.collisions(rows)["coverage"] == {
        "conflicting_groups": 1,
        "underdetermined": 2,
        "min_errors": 1,
    }
    assert lab.collisions(rows)["answer"]["min_errors"] == 0
    with pytest.raises(ValueError):
        lab.scoring_mask(rows, known_clock="yes")


def test_single_receipt_with_known_version_can_still_hide_an_id():
    rows = [("same", False, ("a",), False), ("same", False, ("a", "b"), False), ("same", True, ("a",), True)]
    assert lab.scoring_mask(rows) == [{"answer": False, "coverage": False}] * 3
    assert lab.scoring_mask(rows, known_clock=True) == [
        {"answer": False, "coverage": True},
        {"answer": False, "coverage": True},
        {"answer": True, "coverage": True},
    ]
    assert lab.collisions(rows, known_clock=True)["answer"]["min_errors"] == 1


def test_no_unicode_or_whitespace_normalization_and_no_hidden_fields_in_result():
    rows = [(s, False, ("hidden",), i == 0) for i, s in enumerate(("a\n", "a\r\n", "a", "Ａ"))]
    counts = lab.collisions(rows)
    assert counts["distinct"] == 4 and "hidden" not in str(counts)
    assert all(row["coverage"] for row in lab.scoring_mask(rows))


def test_only_move_the_control_row_and_preserve_the_original_fixture(monkeypatch):
    probe = lab.study.lab
    monkeypatch.setattr(probe.forms, "fixture", lambda *a, **opts: opts["container_lines"].splitlines())
    for inside in (True, False):
        before = probe.fixture(None, None, "short", inside)
        after = probe.fixture(None, None, "short", inside, early=False)
        assert len(before) == len(after) == 6
        assert [i for i in range(6) if before[i] != after[i]] == [1]
        assert "d93" in before[1] and before[1].count("16.580Z") == 2
        assert before[1].replace("16.580Z", "15.950Z") == after[1]
