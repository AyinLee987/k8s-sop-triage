"""The R303 reference never depends on the detector's tags or on the final diagnosis."""

import pytest
from test_endpoint_query import IP, query
from test_query_comparison import COMPILE, DENIED, ITERATE, SELECTOR, entry
from test_tool_localization_query import _raw

from scripts import pilot_notice_score as score
from scripts import pilot_tool_receipts as obs


def test_concurrent_errors_hidden_by_success_preserve_original_request_indices():
    raw = _raw(
        [entry(error=DENIED), entry(error=COMPILE), entry(error=ITERATE)], [entry()]
    )
    history = raw["messages"]
    history[3:6] = history[3:6][::-1]
    rows = obs.audit(history, raw["tool_calls"][::-1])
    assert [r["outcome"] for r in rows] == [
        "permission",
        "jq_syntax",
        "jq_runtime",
        "empty",
    ]
    notice = {"state": "first", "phase": "draft", "turn": 1, "items": [{"issued": 2}]}
    found = score.score(rows, notice)
    assert (
        found["reference"] == {"turn": 1, "ids": [2, 3]} and found["match"] == "partial"
    )
    assert found["outer_match"] == "miss"
    assert score.compare({"turn": 1, "ids": [1]}, found["reference"]) == "wrong_sibling"


@pytest.mark.parametrize(
    "kind", ["body", "archive", "id", "ambiguous", "echo", "duplicate"]
)
def test_inconsistent_results_are_not_accepted(kind):
    raw = _raw([entry(error=COMPILE)])
    reply, calls = raw["messages"][3], raw["tool_calls"]
    if kind == "body":
        reply["content"] += " "
    elif kind == "archive":
        calls[0]["result"]["data"] += " "
    elif kind == "id":
        calls[0]["tool_call_id"] = "unknown"
    elif kind == "ambiguous":
        reply["status"] = "error"
    elif kind == "echo":
        calls[0]["result"]["params"]["kind"] = "different"
    else:
        calls.extend(calls)
    with pytest.raises(ValueError):
        obs.audit(raw["messages"], calls)


def test_diagnostic_text_inside_returned_rows_and_selector_in_arguments():
    raw = _raw(
        [
            query(IP, [{"stderr": COMPILE}]),
            entry("table", expr=SELECTOR),
            entry("table", error=SELECTOR),
        ]
    )
    rows = obs.audit(raw["messages"], raw["tool_calls"])
    assert [r["outcome"] for r in rows] == ["returned", "empty", "selector"]


def test_unrecognized_stderr_remains_unresolved():
    raw = _raw([entry(error="interrupted")])
    rows = obs.audit(raw["messages"], raw["tool_calls"])
    assert rows[0]["outcome"] == "unresolved"
    with pytest.raises(ValueError):
        score.score(rows, {"state": "quiet"})


@pytest.mark.parametrize(
    ("candidate", "label"), [(None, "miss"), (1, "early"), (2, "exact"), (3, "late")]
)
def test_earlier_call_cannot_take_credit_for_later_one(candidate, label):
    assert (
        score.compare(
            {"turn": candidate, "ids": [1]} if candidate else None,
            {"turn": 2, "ids": [1]},
        )
        == label
    )


def test_score_matches_the_sealed_files():
    saved = score.verified()
    assert saved["calls"] == sum(saved["outcomes"].values()) == 711
    assert saved["first_rejected_calls"] == 22 and saved["investigations"] == 17
    assert saved["warning"] == {
        "draft_exact": 6,
        "draft_partial": 1,
        "draft_early": 7,
        "draft_late": 1,
        "reply_exact": 2,
        "quiet_neither": 1,
    }
    assert sum(bool(e["reference"]) for e in saved["reports"].values()) == 17
