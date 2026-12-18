"""The stream verifier must check timing, ties, field gaps and unchanged suppression."""

from copy import deepcopy

import pytest

from scripts import drift_stream_replay as replay

_PAIR = [{"turn": 2, "issued": n} for n in (2, 3)]
_REPORT = {"turn": 3, "issued": None}
_GAP = {"turn": 1, "issued": 1}
_OFFLINE = {
    "turns": 3,
    "first": _PAIR,
    "events": [*_PAIR, _REPORT],
    "gaps": [_GAP],
}


def _steps():
    return [
        ({"turn": 1, "events": [], "gaps": [dict(_GAP)]}, []),
        ({"turn": 2, "events": deepcopy(_PAIR), "gaps": []}, deepcopy(_PAIR)),
        ({"turn": 3, "events": [dict(_REPORT)], "gaps": []}, deepcopy(_PAIR)),
    ]


def test_proof_agrees_at_each_boundary():
    assert replay.check(_steps(), _OFFLINE) == {
        "affected_runs": 1,
        "tool_events": 2,
        "answer_events": 1,
        "field_gaps": 1,
        "decisions": 3,
    }


@pytest.mark.parametrize("issue", ["truncated", "leak", "tie", "gap", "later", "wrong_turn", "wrong_id"])
def test_disagreement_fails_closed(issue):
    steps = _steps()
    if issue == "truncated":
        steps.pop()
    elif issue == "leak":
        steps[0][1].extend(_PAIR)
    elif issue == "tie":
        steps[1][1].pop()
    elif issue == "gap":
        steps[0][0]["gaps"].clear()
    elif issue == "later":
        steps[-1][1].clear()
    elif issue == "wrong_turn":
        steps[1][0]["turn"] = 1
    else:
        steps[1][0]["events"][1]["issued"] = 4
    with pytest.raises(ValueError):
        replay.check(steps, _OFFLINE)
