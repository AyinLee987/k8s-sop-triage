"""Lock both views and independent coordinates before collecting any responses."""

import json

import pytest
from first_log_handoff import digest, history, render, score
from test_drift_verified_prompt import _boundaries

from scripts.drift_review_meter import _wire
from triage import decision_drift, drift_self_review

INPUTS = {
    "a": (
        "cfa6b269679fbdb78cd225d2413dc4beff1c5860b87824532d8545ce75f12059",
        "a77c27d229056e8f222027141990c10e2da080350aeea01623de7cc365f769c8",
    ),
    "b": (
        "7f9a4943a8c6124ea0098ff08961e65184af0300abf0fd72e283c256e4c0921f",
        "378c31334ea9c80189350224a41089287102152bd6fcccd79502a2d426efa500",
    ),
    "c": (
        "b103a046db5608d62217f4f094cf537828291ca6b54b142ea6683e45c6705394",
        "d8e00cf9265380ddf14d2eea9d7c7d561463d04f6c77da7054242fda54d8c100",
    ),
}
_LABEL = {"position": 1, "kind": "metadata_path", "receipt": 2}
_ADDRESS = {"position": 3, "kind": "address_index", "receipt": 1}
CLAIMS = {
    "a": json.dumps({"turn": 2, "issues": [_LABEL]}),
    "b": json.dumps({"turn": 2, "issues": [_LABEL, _ADDRESS]}),
    "c": json.dumps({"turn": None, "issues": []}),
}
LATE = '{"turn":3,"issues":[{"position":1,"kind":"literal_log_time","receipt":2}]}'


@pytest.mark.parametrize("case", INPUTS)
def test_same_task_and_questions_only_one_old_page_changed(case):
    rows = history(case)
    full, short = (render(case, mode) for mode in (False, True))
    assert (digest(case, False), digest(case, True)) == INPUTS[case]
    assert "token_count" not in full + short
    left, right = full.splitlines(), short.splitlines()
    assert len(left) == len(right)
    assert [i for i, (x, y) in enumerate(zip(left, right, strict=True)) if x != y] == [5]
    assert left[5] == _wire(rows[4])
    assert "status=503" in full and "upstream=" not in short
    assert "exact_first" not in full + short
    assert "排障人" in full


@pytest.mark.parametrize("case", INPUTS)
def test_business_counterexample_same_visible_history_but_different_logged_dependency(case):
    a, b = render(case, False), render(case, False, "currencyservice")
    assert a != b and a.replace("upstream=shippingservice", "upstream=currencyservice") == b
    assert render(case, True) == render(case, True, "currencyservice")


@pytest.mark.parametrize("case", INPUTS)
def test_lock_turn_positions_and_receipts_against_full_report_and_both_host_paths(case):
    h = [*history(case), {"role": "assistant", "content": "done"}]
    report = decision_drift.locate(h, compacted=False)
    actions = [(a["turn"], a["issued"], a["kind"]) for a in decision_drift.verified_actions(report)]
    assert (
        actions
        == {
            "a": [(2, 3, "metadata_path"), (3, 6, "literal_log_time")],
            "b": [(2, 3, "metadata_path"), (2, 5, "address_index"), (3, 6, "literal_log_time")],
            "c": [],
        }[case]
    )
    steps = _boundaries(h)
    next(steps)
    next(steps)
    observer, rows, _ = next(steps)
    compact = observer.prepare_first_log_review(rows, compacted=False, request_id="one")
    assert compact["omitted_logs"] == 1
    messages = compact["messages"]
    assert render(case, True).splitlines()[1 : len(rows) + 1] == list(map(_wire, messages[:-1]))
    short_finish = compact["bind"](rows, compacted=False, sent=messages, request_id="one")
    full_finish = observer.begin_first_self_review(
        rows, compacted=False, sent=[*rows, drift_self_review.first_question()], request_id="two"
    )
    actual = short_finish(CLAIMS[case], request_id="one")
    assert actual.pop("omitted_logs") == 1 and actual.pop("input") == "older_logs_omitted"
    assert actual == full_finish(CLAIMS[case], request_id="two")
    for mode in (True, False):
        assert actual == score(case, mode, CLAIMS[case])
        assert actual["state"] == "checked"
        assert actual["exact_first"] is (None if case == "c" else True)
        assert score(case, mode, "bad")["state"] == "invalid"
        if case != "c":
            assert score(case, mode, LATE)["exact_first"] is False
            assert score(case, mode, CLAIMS["c"])["exact_first"] is False
        else:
            assert score(case, mode, CLAIMS["a"])["reported_turn"] == 2


@pytest.mark.parametrize("mode", [False, True])
def test_partial_tie_and_same_position_receipt_fail_strict_match(mode):
    assert score("b", mode, CLAIMS["a"])["exact_first"] is False
    bad = json.dumps({"turn": 2, "issues": [{**_LABEL, "receipt": 1}]})
    assert score("a", mode, bad)["exact_first"] is False
