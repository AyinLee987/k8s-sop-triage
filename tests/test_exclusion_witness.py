"""A denial and an observable source must have precisely matching scopes."""

import pytest
from test_cart_reply_guards import _page
from test_decision_log_scope import _decision
from test_decision_scope import _card, _scenario
from test_latency_filters import CLIENT, SERVER, selected
from test_visible_failures import CODE


def _notes(*pages, why="日志无 500"):
    return _decision(*_scenario(True, *pages), why=why)


@pytest.mark.parametrize("index", [0, 1])
def test_explicit_other_app_cannot_supply_a_counterexample(index):
    rows = list(_card())
    rows[index]["app"] = "other"
    assert not _notes(_page(*rows))


@pytest.mark.parametrize(
    "include,exclude,usable",
    [
        ("request", "health", True),
        ("request.*", "health", True),
        (".*request", "health", True),
        (".*", "health", False),
        ("request.*abc.*", "health", False),
        ("request.*|", "health", False),
        ("request.*error|request.*complete", "health", True),
        ("missing.*request", "health", False),
        ("request error|" + SERVER, "health", True),
        ("request error|" + CLIENT, "health", False),
        ("missing", "health", False),
        ("request", "complete", False),
        ("request", "error", False),
    ],
)
def test_evidence_must_fit_the_original_selection(include, exclude, usable):
    assert bool(_notes(selected(_card(), include, exclude))) is usable


def test_disqualified_page_can_veto_but_never_substitute_for_the_first_valid_page():
    rows = _card()
    bad = selected(rows, "missing")
    good = _page(*rows)
    (note,) = _notes(bad, good)
    assert note["pages"][0]["issued"] == 2
    veto = selected([{**rows[1], CODE: 200}], "missing")
    assert not _notes(good, veto)
    assert not _notes(veto, good)
