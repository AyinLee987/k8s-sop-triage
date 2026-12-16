"""Mixed synthetic batches, including unrelated tools and out-of-order replies. No dispatch."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_query import ADDRESS, query
from test_log_filter_guard import CONFLICT
from test_query_visibility import PRIVATE
from test_table_columns import _REPAIRED, _service, _table
from test_table_dispatch import _prefix, _reduced
from test_trajectory_cost import SECRET, result

from triage import dispatch_review


def _other():
    return result(name="private-unrelated-tool", params={"value": "private-marker"})


def _plan(messages):
    original = deepcopy(messages)
    review = dispatch_review.plan(messages)
    assert messages == original
    assert review.state == "ready" and isinstance(review.items, tuple)
    assert review.turn == sum(m["role"] == "assistant" for m in messages)
    assert review.batch_size == len(messages[-1]["tool_calls"])
    summary = review.summary()
    assert summary == {
        "state": review.state,
        "turn": review.turn,
        "batch_size": review.batch_size,
        "items": [item.summary for item in review.items],
    }
    rendered = json.dumps(summary, allow_nan=False, ensure_ascii=False) + repr(review) + repr(review.items)
    for private in (
        SECRET,
        PRIVATE,
        "private-",
        CONFLICT["pod_name"],
        "jq_expr",
        ".metadata.name",
        ".endpoints",
        "SYNTH_1",
        "PORT_27",
        '"params"',
    ):
        assert private not in rendered
    for item in review.items:
        assert item.summary["advice"] and item.summary["reason"]
        assert (item.params is None) == (item.summary["action"] == "verify")
    return review.items


def _positions(items):
    keys = ("issued", "position", "category", "action", "prior")
    return [tuple(item.summary[k] for k in keys) for item in items]


def test_mixed_batch_binds_each_preview_to_its_own_request_and_prior_error():
    table, endpoint = _reduced(label="app=private-label"), query(SECOND)
    messages = _prefix(
        [_bad(), _other(), _service(label="app=private-label")],
        [_other()],
        [_other(), table, result(params=CONFLICT), endpoint],
    )
    # The fixture delivers replies in reverse order. Moving only the replies cannot renumber requests.
    assert messages[3]["tool_call_id"] == messages[2]["tool_calls"][-1]["id"]
    expected = [
        (6, 2, "table_columns", "preview", [3]),
        (7, 3, "log_filter", "verify", []),
        (8, 4, "endpoint", "preview", [1]),
    ]
    items = _plan(messages)
    assert _positions(items) == expected
    assert items[0].params == {**table["result"]["params"], "columns": _REPAIRED}
    assert items[2].params == {**endpoint["result"]["params"], "jq_expr": CORRECT}
    messages[3:6] = reversed(messages[3:6])
    assert _plan(messages) == items


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("collision", ["endpoint", "table"])
def test_parallel_collision_suppresses_only_the_competing_projection(collision, reverse):
    other = query(CORRECT) if collision == "endpoint" else _table("services", _REPAIRED)
    batch = [_reduced(), query(SECOND), other]
    messages = _prefix([_bad(), _service()], batch[::-1] if reverse else batch)
    items = _plan(messages)
    if collision == "endpoint":
        position = 3 if reverse else 1
        assert _positions(items) == [(2 + position, position, "table_columns", "preview", [2])]
        assert items[0].params["columns"] == _REPAIRED
    else:
        assert _positions(items) == [(4, 2, "endpoint", "preview", [1])]
        assert items[0].params["jq_expr"] == CORRECT


def test_parallel_attempts_cannot_borrow_a_sibling_error_but_an_intrinsic_filter_still_warns():
    messages = _prefix([_bad(), _service(), result(params=CONFLICT), query(SECOND), _reduced()])
    assert _positions(_plan(messages)) == [(3, 3, "log_filter", "verify", [])]


def test_address_readiness_and_text_filtered_columns_both_require_review_without_edits():
    messages = _prefix(
        [_service(pattern="private-text"), _bad()],
        [query(ADDRESS), _other(), _reduced(pattern="private-text")],
    )
    items = _plan(messages)
    assert _positions(items) == [
        (3, 1, "endpoint", "verify", [2]),
        (5, 3, "table_columns", "verify", [1]),
    ]
    assert items[0].summary["reason"] == "readiness_not_filtered"
