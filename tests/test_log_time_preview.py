"""A chosen open end is a private, single-position edit, with full batch rechecking."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED
from test_log_filter_dispatch import _batch, _request
from test_log_filter_guard import CONFLICT
from test_table_dispatch import _prefix
from test_trajectory_cost import result

from triage import dispatch_draft, dispatch_review

_LOOKBACK = {
    **FIXED,
    "start_time": "-900",
    "end_time": "null",
    "filter": "timeout|retry",
    "limit": 120,
}


def _input(*queries):
    return [_batch(*(_request(n, json.dumps(q)) for n, q in enumerate(queries, 1)))]


@pytest.mark.parametrize("position", [1, 2])
def test_preserve_sibling_metadata_and_exact_bytes_outside_one_value(position):
    prefix = _input(_LOOKBACK, {**_LOOKBACK, "limit": 10})
    batch = prefix[-1]["tool_calls"]
    fn = batch[position - 1]["function"]
    old = fn["arguments"].replace(
        '"end_time": "null"', '"end_\\u0074ime" :\r\n "n\\u0075ll"'
    )
    fn["arguments"] = old
    before = deepcopy(prefix)
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"
    draft = dispatch_draft.preview_open_log_end(prefix, position=position)
    assert draft.summary() == {"state": "ready", "positions": [position]}
    assert "private" not in repr(draft) and "timeout" not in repr(draft)
    expected = deepcopy(prefix[-1])
    expected["tool_calls"][position - 1]["function"]["arguments"] = old.replace(
        r'"n\u0075ll"', "null"
    )
    assert draft.message == expected
    (remaining,) = dispatch_review.plan([draft.message], static_checks=True).items
    assert (
        remaining.summary["position"] == 3 - position
        and remaining.summary["category"] == "log_time"
    )
    assert (
        dispatch_draft.preview_open_log_end([draft.message], position=position).state
        == "unchanged"
    )
    draft.message["tool_calls"].clear()
    assert prefix == before


@pytest.mark.parametrize("position", [False, True, 0, -1, 2, "1", None, 1.0])
def test_require_one_explicit_position_in_the_pending_batch(position):
    draft = dispatch_draft.preview_open_log_end(_input(_LOOKBACK), position=position)
    assert draft == dispatch_draft.Draft("invalid")


@pytest.mark.parametrize("bound", [None, "", "2025-01-01T00:01:03Z", "null ", "NULL"])
def test_do_not_change_an_unrelated_bound(bound):
    prefix = _input({**_LOOKBACK, "end_time": bound})
    assert dispatch_draft.preview_open_log_end(
        prefix, position=1
    ) == dispatch_draft.Draft("unchanged")


@pytest.mark.parametrize(
    "change",
    [
        {"start_time": "2025-01-01T00:00:00Z"},
        {"start_time": None},
        {"start_time": ""},
        {"start_time": "-0"},
        {"start_time": "-40s"},
        {"start_time": "-9999999999"},
        {"filter": " null "},
        {"exclude_filter": "null"},
        {"filter": "timeout|null"},
        {"filter": ".*"},
        {"filter": "timeout", "exclude_filter": "TIMEOUT"},
        {"filter": CONFLICT["filter"], "exclude_filter": CONFLICT["exclude_filter"]},
        {"limit": True},
        {"namespace": "other"},
        {"extra": 1},
    ],
)
def test_ambiguous_unbounded_or_conflicting_request_is_held(change):
    prefix = _input({**_LOOKBACK, **change})
    assert dispatch_draft.preview_open_log_end(
        prefix, position=1
    ) == dispatch_draft.Draft("held")


@pytest.mark.parametrize("prior", [True, False])
@pytest.mark.parametrize("omit_default", [True, False])
def test_never_propose_a_duplicate_even_when_the_serializer_would_fill_a_default(
    prior, omit_default
):
    other = {**_LOOKBACK, "end_time": None}
    if omit_default:
        del other["exclude_filter"]
    if prior:
        prefix = _prefix([result(params=other)], [result(params=_LOOKBACK)])
    else:
        prefix = _input(_LOOKBACK, other)
    before = deepcopy(prefix)
    assert dispatch_draft.preview_open_log_end(
        prefix, position=1
    ) == dispatch_draft.Draft("held")
    assert prefix == before


def test_ambiguous_history_cannot_select_a_target():
    prefix = _input(_LOOKBACK, _LOOKBACK)
    prefix[-1]["tool_calls"][1]["id"] = prefix[-1]["tool_calls"][0]["id"]
    assert dispatch_draft.preview_open_log_end(
        prefix, position=1
    ) == dispatch_draft.Draft("invalid")
