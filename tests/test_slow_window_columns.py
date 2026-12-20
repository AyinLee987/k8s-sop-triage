"""Equal counts must not hide a different stage elsewhere on the same Pod row."""

from copy import deepcopy

import pytest
from test_drift_log_citations import _pair
from test_drift_log_columns import _HEADER, _check, _ticket
from test_drift_verified_prompt import _boundaries
from test_route_counts import POD, success

from scripts import slow_window_columns as audit
from triage import decision_log_citations, decision_log_limits


def _source():
    return _pair(success(matched=48, available=40), success(three=True, matched=2, available=2))


_DRAFT = _HEADER + f"| {POD} | 48（#1） | 2 (#2) |"


@pytest.mark.parametrize("target", ["matched", "available"])
def test_verified_tie_supports_scope_but_never_reveals_a_stage(target):
    rows = _source()
    contract = _ticket()
    contract["columns"][1]["stage"] = target
    before = deepcopy((rows, contract))
    result = _check(_DRAFT, contract, rows)
    assert not result["unverified_rows"]
    x, y = result["cells"]
    assert (x["check"], x["stage"], x["issued"], x["available"]) == ("other_stage", "matched", 1, 40)
    assert (y["check"], y["stage"], y["issued"]) == ("as_requested", "both", 2)
    assert y["available"] == y["matched"] == 2
    assert _DRAFT[slice(*x["number_span"])] == "48"
    assert _DRAFT[slice(*y["citation_span"])] == "#2"
    assert _check(_DRAFT, contract, [rows[0], *rows[1:][::-1]]) == result
    assert not decision_log_citations.review(rows, _DRAFT)["cells"]
    assert [x["issued"] for x in decision_log_limits.review(rows)["pages"]] == [1]
    assert (rows, contract) == before


@pytest.mark.parametrize(
    "case", ["all_equal", "value", "filter", "duplicate", "scope", "switched", "cut", "full", "extra"]
)
def test_equal_companion_still_requires_explicit_agreement(case):
    draft = _DRAFT
    contract = _ticket()
    rows = _source()
    if case == "all_equal":
        rows = _pair(success(matched=48, available=48), success(three=True, matched=2, available=2))
    elif case == "value":
        draft = draft.replace("2 (", "3 (")
    elif case == "filter":
        contract["columns"][1]["filter"] = "wrong"
    elif case == "scope":
        contract["end_time"] = "other"
    elif case == "duplicate":
        draft = draft.replace("#2", "#1")
    elif case == "switched":
        draft = draft.replace("#2", "#1").replace("#1）", "#2）")
    elif case == "cut":
        next(r for r in rows[1:] if r["tool_call_id"] == rows[0]["tool_calls"][1]["id"])["content"] = "cut"
    elif case == "full":
        rows = _pair(success(matched=48, available=40), success(three=True, matched=1, available=1))
        draft = draft.replace("2 (", "1 (")
    else:
        draft = draft.replace("2 (", "2/2 (")
    assert _check(draft, contract, rows)["state"] == "not_checked"


def test_live_strict_column_entry_does_not_overwrite_observed_receipts():
    rows = _source()
    for c in rows[0]["tool_calls"]:
        c["type"] = "function"
    actor, h, _ = next(
        _boundaries([{"role": "user", "content": "request"}, *rows, {"role": "assistant", "content": "done"}])
    )

    def inspect(prefix):
        return actor.log_column_checks(prefix, compacted=False, draft=_DRAFT, contract=_ticket())

    result = inspect(h)
    assert result["cells"][1]["stage"] == "both"
    assert inspect(h[:-1]) is None and inspect([*h[:2], *h[2:][::-1]]) is None
    assert inspect(h) == result


def test_replay_never_uses_an_author_as_the_count_source():
    expected = audit.ticket()
    assert expected["columns"][0]["filter"] != expected["columns"][1]["filter"]
    assert all(c["stage"] == "available" for c in expected["columns"])
    assert audit.records.answers()["B2"][0].startswith("| Pod |")
