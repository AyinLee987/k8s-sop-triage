"""Only synthetic assistant and tool messages. No historical traces or backend."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_log_stages import POD, STAMP, TERM, page, record

from triage import log_parallel, log_retry

_WINDOW = {"start_time": "2025-12-31T23:59:58Z", "end_time": "2025-12-31T23:59:59Z"}
_MOVING = {"start_time": "-60", "end_time": None}
_CASES = {"include": {"matched": 0}, "time": {}, "moving": _MOVING, "nonempty": {}}


def _history(priors, *next_calls):
    plans = [*priors, *(next_calls or ({},))]
    messages = record(*(page(**(_WINDOW | changes)) for changes in plans))["messages"]
    requests = [m["tool_calls"][0] for m in messages if m.get("tool_calls")]
    replies = [m for m in messages if m["role"] == "tool"]
    indices = {r["id"]: n for n, r in enumerate(requests, 1)}
    n = len(priors)
    first = {"role": "assistant", "tool_calls": requests[:n]}
    current = {"role": "assistant", "tool_calls": requests[n:]}
    return [first, *replies[:n], current], replies[n:], indices


def _check(messages, indices):
    before = deepcopy((messages, indices))
    legacy = log_retry.scan(messages, indices)
    result = log_parallel.assess(messages, indices)
    assert before == (messages, indices)
    assert log_retry.scan(messages, indices) == legacy
    selected = {d["call"]: d["prior"] for d in legacy["decisions"] if d["state"] == "parallel"}
    assert selected == {number: d["prior"] for number, d in result.items()}
    assert all("bounds" not in d for d in legacy["decisions"] if d["state"] == "parallel")
    assert not any(s in json.dumps(result) for s in (POD, STAMP, TERM, "private", "boutique", "tool_call_id"))
    return result


@pytest.mark.parametrize("a,b", tuple(product(_CASES, repeat=2)))
def test_all_snapshots_must_independently_have_zero_upper_bound(a, b):
    messages, _, indices = _history([_CASES[a], _CASES[b]], {"limit": 77})
    first, left, right, current = messages
    for kind, reply in ((a, left), (b, right)):
        if kind == "nonempty":
            reply["content"] = reply["content"].replace("\n" + "=" * 80, "private log line\n" + "=" * 80, 1)
    result = _check(messages, indices)
    assert result == _check([first, right, left, current], indices)
    if a == b == "nonempty":
        assert result == {}
        return
    expected = {"include": "zero", "time": "zero", "moving": "possible", "nonempty": "unverified"}
    step = result[3]
    assert step["turn"] == 2 and step["prior"] == [1, 2]
    assert [r["call"] for r in step["pages"]] == [1, 2]
    assert [r["visible_from"] for r in step["pages"]] == [2, 2]
    assert [r["state"] for r in step["pages"]] == [expected[a], expected[b]]
    assert step["warn"] is (a in ("include", "time") and b in ("include", "time"))
    if "nonempty" in (a, b):
        assert step["state"] == "unverified"
    else:
        assert step["state"] == ("zero" if step["warn"] else "possible")


def test_separate_bounds_never_sum_filter_counts_or_discard_a_positive_lower_bound():
    messages, _, indices = _history(
        [{"matched": 0}, {"matched": 17, "excluded": 4, "multi": True}, {"total": 0, "matched": 0}],
        {"start_time": None, "end_time": None},
    )
    row = _check(messages, indices)[4]
    assert not row["warn"] and row["state"] == "possible"
    assert "bounds" not in row
    assert [p["bounds"] for p in row["pages"]] == [[0, 0], [13, 13], [0, 0]]
    assert [p["stage"] for p in row["pages"]] == ["include", "time", "source"]


def test_parallel_current_requests_share_only_prior_visible_evidence_and_keep_supplied_indices():
    prefix, extra, _ = _history([{"matched": 0}, {}], {"limit": 35}, {"filter": None})
    indices = {"0": 12, "1": 8, "2": 2, "3": 25}
    result = _check(prefix, indices)
    assert result[2]["warn"] and not result[25]["warn"]
    assert all(row["prior"] == [8, 12] and row["turn"] == 2 for row in result.values())
    assert [page["stage"] for page in result[2]["pages"]] == ["time", "include"]
    assert log_parallel.assess(tuple(prefix), indices) == result
    for messages in (extra, extra[::-1], extra[:1]):
        assert _check([*prefix, *messages], indices) == result
    extra[0].update(status="error", content="private")
    assert _check([*prefix, *extra], indices) == result


@pytest.mark.parametrize(
    "window,clock,warn",
    [
        ({}, "same", True),
        ({"start_time": "2025-12-31T23:59:57Z"}, "extends", False),
        ({"start_time": "2025-12-31T23:59:58.100Z"}, "unknown", False),
        (_MOVING, "moving", False),
        ({"start_time": None, "end_time": None}, "unbounded", False),
    ],
)
def test_only_proven_time_containment_can_reuse_timed_out_lines(window, clock, warn):
    messages, _, indices = _history([{"matched": 0}, {}], window)
    result = _check(messages, indices)[3]
    assert result["pages"][1]["clock"] == clock and result["warn"] is warn


def test_different_reasons_can_prove_zero_with_independent_windows():
    messages, _, indices = _history(
        [{"start_time": "2025-12-31T23:59:00Z"}, {**_MOVING, "matched": 0}, {"excluded": 43}],
        {"limit": 99},
    )
    result = _check(messages, indices)[4]
    assert result["state"] == "zero" and result["warn"]
    assert [r["clock"] for r in result["pages"]] == ["contained", "moving", "same"]
    assert [r["reason"] for r in result["pages"]] == ["time_subset", "same_include", "same_exclude"]


@pytest.mark.parametrize(
    "damage",
    ["unclosed", "bad_id", "echo", "footer", "status", "name", "images", "arguments", "hidden", "current"],
)
def test_ambiguous_control_or_current_query_cannot_issue_a_warning(damage):
    change = {"end_time": "2026-01-01T00:01:00Z"} if damage == "unclosed" else {}
    messages, _, indices = _history([{}, change])
    first, _, reply, current = messages
    if damage == "bad_id":
        reply["content"] = reply["content"].replace('"tool_call_id": "1"', '"tool_call_id": "0"')
    if damage == "echo":
        reply["content"] = reply["content"].replace(TERM, "private", 1)
    if damage == "footer":
        reply["content"] = reply["content"][:-10]
    if damage == "status":
        reply["status"] = "error"
    if damage == "name":
        reply["name"] = "other"
    if damage == "images":
        reply["images"] = ["private"]
    if damage == "arguments":
        first["tool_calls"][1]["arguments"] = "private"
    if damage == "hidden":
        reply["data"] = "private"
    if damage == "current":
        current["tool_calls"][0]["function"]["tool_name"] = "other"
    row = _check(messages, indices)[3]
    assert row["state"] == "unverified" and not row["warn"]
    assert "bounds" not in row["pages"][1]
    if damage == "unclosed":
        assert row["pages"][1]["kind"] == "unclosed"


def test_impossible_old_counters_never_count_as_proof():
    messages, _, indices = _history([{}, {"filter": "timeout", "exclude_filter": "time"}])
    row = _check(messages, indices)[3]
    assert row["state"] == row["pages"][1]["state"] == "inconsistent"
    assert not row["warn"]


@pytest.mark.parametrize("case", ["other_pod", "namespace", "non_log", "unknown", "unsupported"])
def test_parallel_means_same_namespace_and_exact_pod(case):
    peer = {
        "other_pod": {"pod_name": POD + "-other"},
        "namespace": {"namespace": "other"},
        "unsupported": {"limit": 0},
    }.get(case, {})
    messages, _, indices = _history([{}, peer])
    req = messages[0]["tool_calls"][1]["function"]
    if case == "non_log":
        req["name"] = messages[2]["name"] = "fetch_skill"
    if case == "unknown":
        req["arguments"] = "{"
    result = _check(messages, indices)
    if case == "unsupported":
        assert not result[3]["warn"] and result[3]["state"] == "unverified"
    else:
        assert not result


def test_non_target_peers_are_not_control_pages():
    messages, _, indices = _history([{}, {"pod_name": "cartservice-opaque"}, {}, {"namespace": "other"}])
    row = _check(messages, indices)[5]
    assert row["warn"] and row["prior"] == [1, 3]


def test_pending_overlap_or_a_newer_attempt_must_not_reuse_the_old_batch():
    messages, _, indices = _history([{}, {}, {}])
    assistant, a, b, c, current = messages
    older = {"role": "assistant", "tool_calls": [assistant["tool_calls"].pop(0)]}
    assert not _check([assistant, b, current], indices)
    assert not _check([older, assistant, b, c, current], indices)
    assert not _check([older, assistant, a, b, c, current], indices)
    assert _check([older, a, assistant, b, c, current], indices)[4]["prior"] == [2, 3]
    # Even a failed newer singleton displaces an older batch.
    a["status"] = "error"
    assert 4 not in _check([assistant, b, c, older, a, current], indices)


def test_a_delayed_peer_is_visible_only_at_the_following_decision():
    messages, _, indices = _history([{}, {"matched": 0}])
    batch, a, b, current = messages
    wait = {"role": "assistant", "content": "private"}
    assert not _check([batch, b, wait, current, a], indices)
    result = _check([batch, b, wait, a, current], indices)[3]
    assert result["warn"] and result["turn"] == 3
    assert [r["visible_from"] for r in result["pages"]] == [3, 2]


@pytest.mark.parametrize("case", ["missing", "duplicate", "orphan", "reused"])
def test_invalid_coordinates_raise_as_in_log_retry_scan(case):
    messages, _, indices = _history([{}, {}])
    if case == "missing":
        del indices["1"]
    if case == "duplicate":
        indices["0"] = indices["1"]
    if case == "orphan":
        messages[1]["tool_call_id"] = "private"
    if case == "reused":
        messages.append(messages[1])
    with pytest.raises(ValueError):
        log_parallel.assess(messages, indices)
