"""An intermediate checklist is a snapshot, not a stream of repeated alarms."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_decision_previews import _history, _run
from test_decision_rank_guard import _TEMPLATES, _TRIPLES, _example

from triage import decision_previews, decision_review


def _rows(card, rev, triple, checkout):
    history, _ = _example(card, rev, triple, checkout)
    rows = _history()
    rows[1] = history[0]
    return rows


@pytest.mark.parametrize(
    ("card", "rev", "case", "checkout"), list(product((True, False), _TEMPLATES, _TRIPLES, (True, False)))
)
def test_middle_snapshot_keeps_a_still_applicable_issue_once(card, rev, case, checkout):
    triple, valid = case
    rows = _rows(card, rev, triple, checkout)
    original = deepcopy(rows)
    issue = decision_review.review(rows[:3]).get("monitor_check")
    assert bool(issue) is not valid
    assert "monitor_check" not in decision_review.review(rows[:5])
    view = decision_previews.inspect(rows[:5])
    assert view.get("monitor_check") == issue
    assert view["tool"]["turn"] == 2 and view["answer"] is None
    assert rows == original


@pytest.mark.parametrize("role", ["system", "developer", "user"])
@pytest.mark.parametrize("scope", decision_previews.SCOPES)
def test_later_instructions_or_repeated_question_invalidate_old_issue(role, scope):
    rows = _rows(True, None, (20, 200, 200), True)
    assert decision_previews.inspect(rows[:5], scope=scope)["monitor_check"]
    for text in ("撤回", rows[1]["content"]):
        amended = rows[:4] + [{"role": role, "content": text}] + rows[4:5]
        assert "monitor_check" not in decision_previews.inspect(amended, scope=scope)


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
def test_cli_shows_the_ongoing_issue_even_in_answer_only_mode(scope):
    rows = _rows(False, None, (20, 200, 200), True)[:5]
    message = json.dumps(rows, ensure_ascii=False).encode()
    packet = _run(message, "--scope", scope, "--json")
    assert packet.returncode == 0 and not packet.stderr
    result = json.loads(packet.stdout)
    assert len(result["monitor_checks"]) == 1 and result["monitor_checks"][0]["reason"] == "slow_count"
    assert result["turns"] == 2 and result["answers"] == 0
    assert result["selected"] == int(scope != "answer")
    assert b"private" not in packet.stdout
