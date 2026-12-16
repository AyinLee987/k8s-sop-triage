"""Synthetic decision prefixes for empty log retries. No archive or tool execution."""

import json
from copy import deepcopy

import pytest
from test_log_stages import POD, STAMP, TERM, page, record

from triage import log_retry

_WINDOW = {"start_time": "2025-12-31T23:59:58Z", "end_time": "2025-12-31T23:59:59Z"}


def _history(*options):
    # Archive numbering is deliberately reversed relative to request order.
    pages = [page(**(_WINDOW | changes)) for changes in options]
    return record(*pages)["messages"], {
        str(i): len(pages) - i for i in range(len(pages))
    }


def _scan(messages, indices):
    issued = {
        r["id"]: indices[r["id"]] for m in messages for r in m.get("tool_calls", [])
    }
    before = deepcopy((messages, issued))
    result = log_retry.scan(messages, issued)
    assert before == (messages, issued)
    assert len(result["decisions"]) == len(issued)
    assert len(result["observations"]) == sum(m["role"] == "tool" for m in messages)
    public = json.dumps(result)
    assert not any(
        token in public
        for token in (POD, TERM, STAMP, "boutique", "LOG QUERY", "tool_call_id")
    )
    return result


def _abstained(decision):
    assert decision["state"] != "compare"
    assert not {"bounds", "stage"}.intersection(decision)


def test_every_prefix_is_frozen_before_its_own_response_and_all_later_decisions():
    messages, indices = _history({}, {"exclude_filter": None}, {"filter": None})
    complete = _scan(messages, indices)
    for stop in range(len(messages) + 1):
        prefix = _scan(messages[:stop], indices)
        for key, rows in prefix.items():
            assert rows == complete[key][: len(rows)]
    first, second, _ = complete["decisions"]
    _abstained(first)
    assert (second["turn"], second["call"], second["prior"]) == (2, 2, [3])
    assert (
        second["state"] == "compare"
        and second["stage"] == "time"
        and second["bounds"] == [0, 0]
    )
    changed, _ = _history(
        {}, {"exclude_filter": None, "matched": 0}, {"pod_name": "frontend-other"}
    )
    changed[-1]["content"] = TERM
    alternate = _scan(changed, indices)
    assert alternate["decisions"][:2] == complete["decisions"][:2]
    assert alternate["observations"][1] != complete["observations"][1]


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_retries_compare_to_the_same_visible_page_not_to_each_other(reverse):
    messages, indices = _history({}, {"exclude_filter": None}, {"filter": None})
    first, reply, second, a, third, b, final = messages
    batch = second["tool_calls"] + third["tool_calls"]
    if reverse:
        batch.reverse()
    prefix = [first, reply, {"role": "assistant", "tool_calls": batch}]
    result = _scan(prefix, indices)["decisions"]
    assert result == _scan([*prefix, b, a, final], indices)["decisions"]
    assert {d["call"]: d["bounds"] for d in result[1:]} == {2: [0, 0], 1: [0, 1957]}
    assert all(d["turn"] == 2 and d["prior"] == [3] for d in result[1:])


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "peer", ["identical", "different_counts", "unverified", "other_pod"]
)
def test_previous_batch_needs_one_unique_page_for_this_exact_pod(peer, reverse):
    changes = {
        "different_counts": {"matched": 2},
        "other_pod": {"pod_name": "frontend-opaque-2"},
    }
    messages, indices = _history({}, changes.get(peer, {}), {"exclude_filter": None})
    first, a, second, b, current = messages[:5]
    first["tool_calls"].extend(second["tool_calls"])
    if peer == "unverified":
        b["content"] = TERM
    replies = [b, a] if reverse else [a, b]
    decision = _scan([first, *replies, current], indices)["decisions"][-1]
    if peer == "other_pod":
        assert decision["state"] == "compare" and decision["prior"] == [3]
    else:
        _abstained(decision)


@pytest.mark.parametrize(
    "problem", ["pending", "id", "echo", "status", "bare", "wrong_name", "unbound"]
)
def test_never_skip_an_unresolved_newer_attempt_to_select_a_stale_empty_page(problem):
    messages, indices = _history({}, {"matched": 2}, {"exclude_filter": None})
    first, old, second, recent, current = messages[:5]
    valid = _scan(messages[:5], indices)["decisions"][-1]
    assert valid["state"] == "compare" and valid["prior"] == [2]
    if problem == "id":
        recent["content"] = recent["content"].replace(
            '"tool_call_id": "1"', '"tool_call_id": "0"'
        )
    elif problem == "echo":
        recent["content"] = recent["content"].replace(TERM, "different", 1)
    elif problem == "status":
        recent["status"] = "error"
    elif problem == "bare":
        recent["content"] = page(**_WINDOW)[1]
    elif problem == "wrong_name":
        recent["name"] = "fetch_skill"
    elif problem == "unbound":
        second["tool_calls"][0]["function"]["arguments"] = "{"
    history = (
        [first, old, second] if problem == "pending" else [first, old, second, recent]
    )
    _abstained(_scan([*history, current], indices)["decisions"][-1])


@pytest.mark.parametrize("returns", [(0, 1), (1, 0), (1,)])
def test_an_older_request_still_outstanding_at_the_next_dispatch_creates_overlap(
    returns,
):
    messages, indices = _history({}, {"matched": 2}, {"exclude_filter": None})
    first, a, second, b, current = messages[:5]
    prefix = [first, second, *((a, b)[i] for i in returns), current]
    result = _scan(prefix, indices)
    assert all(o["visible_from"] == 3 for o in result["observations"])
    for decision in result["decisions"]:
        _abstained(decision)


@pytest.mark.parametrize(
    "problem",
    ["duplicate_id", "same_number", "missing_index", "unknown", "early", "twice"],
)
def test_invalid_coordinates_cannot_create_a_control(problem):
    messages, indices = _history({}, {"exclude_filter": None})
    if problem == "duplicate_id":
        messages[2]["tool_calls"][0]["id"] = "0"
    elif problem == "same_number":
        indices["1"] = indices["0"]
    elif problem == "missing_index":
        del indices["0"]
    elif problem == "unknown":
        messages[1]["tool_call_id"] = "unknown"
    elif problem == "early":
        messages[0], messages[1] = messages[1], messages[0]
    else:
        messages.insert(2, deepcopy(messages[1]))
    with pytest.raises(ValueError):
        log_retry.scan(messages, indices)
