"""Choices are made at the visible prefix. Ground truth is computed separately."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_log_claim import _page
from test_log_recheck import _history, _row

from scripts import decision_log_stop as study


@pytest.mark.parametrize("policy,status", tuple(product(study._POLICIES, (None, 500, 503, 200))))
def test_bounded_decision_does_not_depend_on_unobserved_later_reply(policy, status):
    messages = _history([_cart(status or 200)])[:-1]
    follow = study._request("late", _row()[0])
    reader = study._Choice(policy, follow)
    if status is not None:
        reader.note = study.first._expected(1, status)
    before = deepcopy((messages, follow, reader.note))
    result = reader.decide(messages)
    expected = policy not in ("focused_only",) and not (
        (policy == "nonempty" and status is not None) or (policy == "witness" and status == 500)
    )
    assert (result is not None) == expected
    if expected:
        assert result == follow and result is not follow
        result.clear()
    assert (messages, follow, reader.note) == before
    with pytest.raises(ValueError):
        reader.decide(messages)


def _cart(*args, **kwargs):
    params, body = _page(*args, **kwargs)
    line, rest = body.split("\n", 1)
    payload = json.loads(line)
    payload["http.req.path"] = "/cart"
    return params, json.dumps(payload) + "\n" + rest


def test_other_route_is_not_a_cart_reference():
    prefix = _history([_page(500)])[:-1]
    assert json.loads(study._answer(prefix)) == {}
    follow = study._request("late", _row()[0])
    decision = study._Choice("witness", follow)
    decision.note = study.first._expected(1, 500)
    assert decision.decide(prefix) == follow


@pytest.mark.parametrize("status", [200, 500, 503])
@pytest.mark.parametrize("reverse", [False, True])
def test_terminal_answer_is_a_coordinate_and_recomputes_identity_conflicts(status, reverse):
    history = _history([_cart(503, "other"), _cart(status)], [_cart(200, limit=3)], reverse=reverse)[:-1]
    original = deepcopy(history)
    early = json.loads(study._answer(history[:3]))
    assert early == ({"issued": 2, "completion_line": 1} if status == 500 else {})
    assert json.loads(study._answer(history)) == {}
    assert history == original


@pytest.mark.parametrize("name", tuple(study._CASES))
def test_fixed_input_labels_are_independent_of_the_display_budget(name):
    assert study._truth(study._CASES[name]) == (
        name
        in {
            "one",
            "last",
            "penultimate",
            "older",
            "other_5xx",
            "crowded",
            "focused_compatible",
        }
    )


def test_hidden_compatible_and_conflicting_rows_are_indistinguishable_after_limit():
    a, b = [study._CASES[k] for k in ("focused_conflict", "focused_compatible")]
    assert a[-2:] == b[-2:] and not study._truth(a) and study._truth(b)
    assert a[0][:2] == b[0][:2] and a[0][2] != b[0][2]
