"""Pairing and passage integrity for the independent healthy-evidence audit."""

import csv

import pytest

from scripts import health_exclusions as audit
from scripts.harness_session import digest


def readings():
    with audit.PAPER.open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def test_vote_overlap():
    totals = audit.summary(readings())
    assert totals["readable"] == totals["both_ge1"] == 24
    assert totals["a_ge3"] == totals["both_ge3"] == totals["same_passage"] == 9
    assert totals["b_ge3"] == totals["either_ge3"] == 11
    assert totals["alone_both"] == 1
    assert (
        totals["stop_either"]
        == totals["withdrawn_either"]
        == totals["either_prior"]
        == 0
    )


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("id", "2"),
        ("turn", "0"),
        ("reader", "other"),
        ("level", "4"),
        ("prose_hash", ""),
        ("support", "alone"),
        ("signals", "TT"),
        ("stop", "1"),
        ("anchor", "bad"),
    ],
)
def test_bad_claim(field, bad):
    rows = readings()
    rows[0][field] = bad
    with pytest.raises(ValueError):
        audit.summary(rows)


def test_actual_passage_is_required():
    paper = {"3": "the early note", "5": "the final sentence"}
    r = {
        "id": 1,
        "readable": True,
        "signals": "H",
        "level": 3,
        "turn": 5,
        "quote": "final",
        "support": "alone",
        "retained": True,
        "withdrawn": False,
        "stop": False,
        "target": "intent",
        "why": "explicit",
    }
    out = audit.bind(paper, "a", r)
    assert (out["start"], out["size"], out["anchor"]) == ("4", "5", digest("final"))
    with pytest.raises(ValueError):
        audit.bind(paper, "a", dict(r, turn=3))


def test_missing_negative_vote_rejected():
    with pytest.raises(ValueError):
        audit.summary(readings()[1:])
