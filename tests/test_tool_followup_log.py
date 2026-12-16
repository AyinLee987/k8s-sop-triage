"""Synthetic delayed and parallel follow-ups to a verified log argument failure."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import ERR, FIXED, SECRET, SEP, broken, trace

from triage import log_arguments, tool_evidence, tool_localization, trajectory

_PRIVATE = "private-row-marker"
_TOOL = "fetch_pod_logs"


def _page(params):
    include = params["filter"]
    lines = [
        f"{_PRIVATE} {SECRET} other text",
        SEP,
        "LOG QUERY METADATA",
        SEP,
        "Time Context:",
        "- Query executed at: 2025-01-01T00:02:00Z (UTC)",
        "Query Parameters:",
        f"- Pod: {params['pod_name']}",
        "- Namespace: boutique",
        "- Log source: Current and previous container logs",
        f"- Log time range: {params['start_time']} (UTC) to {params['end_time']} (UTC)",
        "Total logs found before filtering: 1",
    ]
    if include:
        lines += [
            "Filtering Applied:",
            f"  1. Include filter: '{include}'",
            "     → Matched: 1 logs (100.0% of total)",
        ]
    return "\n".join([*lines, "Display: Showing all 1 logs", SEP])


def example(*patches, first=None, same_turn=False):
    """Use one exact success by default. Each supplied patch creates a separate later success."""
    params = [{**FIXED, **changes} for changes in (patches or ({},))]
    raw = trace(first, later=[("success", p, _page(p)) for p in params], same_turn=same_turn)
    calls = {call["tool_call_id"]: call for call in raw["tool_calls"]}
    for msg in raw["messages"]:
        if msg["role"] != "tool":
            continue
        call = calls[msg["tool_call_id"]]
        result = call["result"]
        msg["name"] = _TOOL
        if result["status"] == "success":
            result["data"] = msg["content"]
            meta = {k: call[k] for k in ("tool_name", "tool_call_id")}
            echo = tool_evidence._ECHO + json.dumps(result["params"]) + tool_evidence._END
            msg["content"] = echo + tool_evidence._META + json.dumps(meta) + result["data"]
    return raw


def _audit(raw):
    from triage import tool_followup

    before = deepcopy(raw)
    baseline = tool_localization.locate(raw)
    view = tool_followup.audit(raw)
    assert raw == before
    assert view["state"] == baseline["state"]
    keys = ("call", "turn", "visible_from", "code", "basis")
    assert sorted(tuple(r[k] for k in keys) for r in view["rows"]) == sorted(
        tuple(h[k] for k in keys) for h in baseline["hits"]
    )
    text = json.dumps(view, allow_nan=False)
    for token in (SECRET, ERR, _PRIVATE, FIXED["pod_name"], FIXED["start_time"], "tool_call_id", _TOOL):
        assert token not in text
    return view


def _followup(call, turn, visible, *changed, exact=True):
    return {
        "call": call,
        "turn": turn,
        "visible_from": visible,
        "exact": exact,
        "changed": list(changed),
    }


def _one(raw):
    view = _audit(raw)
    assert view["state"] == "ready"
    (row,) = view["rows"]
    return row


@pytest.mark.parametrize("key", ["filter", "start_time", "end_time"])
def test_a_success_on_the_first_visible_turn_matches_all_issued_fields(key):
    raw = example(first=broken(key=key))
    # JSON object order does not identify a new query.
    req = raw["messages"][2]["tool_calls"][0]
    req["function"]["arguments"] = json.dumps(dict(reversed(list(FIXED.items()))))
    assert _one(raw) == {
        "call": 1,
        "turn": 1,
        "visible_from": 2,
        "code": "log_unquoted",
        "basis": "invalid_json",
        "status": "exact",
        "followups": [_followup(2, 2, 3)],
    }


def test_keep_changed_controls_even_if_an_exact_retry_arrives_later():
    raw = example({"limit": 60, "end_time": "2025-01-01T00:01:04Z"}, {}, {"filter": "other text"})
    raw["tool_calls"].reverse()
    row = _one(raw)
    assert row["call"] == 4 and row["status"] == "exact"
    assert sorted(row["followups"], key=lambda r: r["turn"]) == [
        _followup(3, 2, 3, "end_time", "limit", exact=False),
        _followup(2, 3, 4),
        _followup(1, 4, 5, "filter", exact=False),
    ]


@pytest.mark.parametrize("value", [None, "", FIXED["filter"], "other text"])
def test_a_missing_filter_stays_unknown_even_if_a_retry_supplies_a_value(value):
    raw = example({"filter": value}, {"limit": 80}, first=broken(replacement=""))
    row = _one(raw)
    assert row["code"] == "log_missing_value" and row["status"] == "unknown_value"
    assert row["followups"] == [
        _followup(2, 2, 3, exact=False),
        _followup(3, 3, 4, "limit", exact=False),
    ]


@pytest.mark.parametrize("missing", [False, True])
def test_no_successful_control_does_not_imply_an_attempted_repair(missing):
    raw = trace(broken(replacement="") if missing else broken(), later=[])
    row = _one(raw)
    assert row["status"] == ("unknown_value" if missing else "unseen")
    assert row["followups"] == []


def test_keep_all_tied_controls_despite_reversed_reply_order():
    raw = example({}, {"limit": 70}, {})
    issue, error, a, first, b, second, c, third, final = raw["messages"]
    a["tool_calls"].extend(b["tool_calls"] + c["tool_calls"])
    raw["messages"] = [issue, error, a, third, second, first, final]
    row = _one(raw)
    assert row["status"] == "exact"
    assert sorted(row["followups"], key=lambda r: r["call"]) == [
        _followup(2, 2, 3),
        _followup(3, 2, 3, "limit", exact=False),
        _followup(4, 2, 3),
    ]


def test_followups_keep_arrival_order_even_when_the_earlier_request_was_exact():
    raw = example({}, {"limit": 70})
    request, error, exact, late, other, earlier, final = raw["messages"]
    pause = {"role": "assistant", "content": _PRIVATE}
    raw["messages"] = [request, error, exact, other, earlier, pause, late, final]
    row = _one(raw)
    assert row["status"] == "exact"
    assert row["followups"] == [
        _followup(3, 3, 4, "limit", exact=False),
        _followup(2, 2, 5),
    ]


def test_two_simultaneous_failures_retain_independent_meanings_for_the_same_followup():
    raw = example()
    request, error = raw["messages"][:2]
    second = deepcopy(request["tool_calls"][0])
    second["id"] = "2"
    second["function"]["arguments"] = broken(replacement="")
    request["tool_calls"].append(second)
    other = {**error, "tool_call_id": "2", "content": error["content"].replace('"0"', '"2"')}
    raw["messages"].insert(1, other)
    raw["tool_calls"].append({**deepcopy(raw["tool_calls"][0]), "tool_call_id": "2"})
    first, second = sorted(_audit(raw)["rows"], key=lambda row: row["call"])
    assert first["turn"] == second["turn"] == 1 and first["visible_from"] == second["visible_from"] == 2
    assert first["status"] == "exact" and first["followups"] == [_followup(2, 2, 3)]
    assert second["status"] == "unknown_value" and second["followups"] == [_followup(2, 2, 3, exact=False)]


@pytest.mark.parametrize("when", ["before", "same_turn", "pending", "different_pod"])
def test_an_identical_query_sent_before_error_visibility_or_to_another_pod_is_not_a_retry(when):
    if when == "same_turn":
        raw = example(same_turn=True)
    elif when == "different_pod":
        raw = example({"pod_name": "shippingservice-y"})
    else:
        raw = example()
        request, error, retry, reply, final = raw["messages"]
        if when == "before":
            raw["messages"] = [retry, reply, request, error, final]
        else:
            # The response arrives after the failure, but the request was already outstanding.
            pause = {"role": "assistant", "content": _PRIVATE}
            raw["messages"] = [request, retry, error, pause, reply, final]
    row = _one(raw)
    assert row["status"] == "unseen" and row["followups"] == []


def test_a_delayed_failure_sets_the_retry_boundary_and_each_reply_keeps_its_own_time():
    raw = example({}, {"limit": 70})
    request, error, premature, first, retry, second, final = raw["messages"]
    pause = {"role": "assistant", "content": _PRIVATE}
    raw["messages"] = [request, premature, error, retry, first, pause, second, final]
    row = _one(raw)
    assert row["visible_from"] == 3 and row["status"] == "changed"
    assert row["followups"] == [_followup(3, 3, 5, "limit", exact=False)]


@pytest.mark.parametrize("where", ["call", "result", "reply"])
@pytest.mark.parametrize(
    "patch",
    [
        {"error": _PRIVATE},
        {"status": "no_data"},
        {"return_code": 1},
        {"return_code": False},
        {"images": [_PRIVATE]},
    ],
)
def test_conflicting_success_metadata_cannot_establish_a_repair(where, patch):
    raw = example()
    call = raw["tool_calls"][1]
    {"call": call, "reply": raw["messages"][3], "result": call["result"]}[where].update(patch)
    row = _one(raw)
    assert row["status"] == "unseen" and row["followups"] == []


@pytest.mark.parametrize(
    "damage",
    [
        "bare",
        "metadata_only",
        "no_name",
        "wrong_inner_id",
        "wrong_inner_tool",
        "duplicate_key",
        "echo",
        "missing_params",
        "params",
        "numeric_type",
        "missing_data",
        "saved_body",
        "visible_body",
        "footer",
    ],
)
def test_a_corrupt_exact_comparison_cannot_displace_a_verified_changed_one(damage):
    raw = example({}, {"limit": 60})
    result = raw["tool_calls"][1]["result"]
    msg = raw["messages"][3]
    text = msg["content"]
    if damage == "bare":
        msg["content"] = result["data"]
    elif damage == "metadata_only":
        msg["content"] = text.split("\n", 1)[1]
    elif damage == "no_name":
        del msg["name"]
    elif damage == "wrong_inner_id":
        msg["content"] = text.replace('"tool_call_id": "1"', '"tool_call_id": "2"')
    elif damage == "wrong_inner_tool":
        msg["content"] = text.replace(_TOOL, "other", 1)
    elif damage == "duplicate_key":
        msg["content"] = text.replace('{"tool_name":', '{"tool_name":"other","tool_name":', 1)
    elif damage == "echo":
        msg["content"] = text.replace(FIXED["filter"], "other text", 1)
    elif damage == "missing_params":
        del result["params"]
    elif damage == "params":
        result["params"]["limit"] = 3
    elif damage == "numeric_type":
        result["params"]["limit"] = float(FIXED["limit"])
    elif damage == "missing_data":
        del result["data"]
    elif damage == "saved_body":
        result["data"] = result["data"].replace(_PRIVATE, "another")
    elif damage == "visible_body":
        msg["content"] = text.replace(_PRIVATE, "another")
    else:
        original = result["data"]
        result["data"] = original.replace("- Namespace: boutique", "- Namespace: elsewhere")
        msg["content"] = text.replace(original, result["data"])
    row = _one(raw)
    assert row["status"] == "changed"
    assert row["followups"] == [_followup(3, 3, 4, "limit", exact=False)]


def test_bare_success_can_be_a_legacy_comparison_but_cannot_be_a_verified_followup():
    raw = trace()
    assert log_arguments.inspect(raw, trajectory.review(raw))["rows"][0]["comparisons"][0]["exact"]
    row = _one(raw)
    assert row["status"] == "unseen" and row["followups"] == []


@pytest.mark.parametrize("failure", ["malformed", "response_after_final", "compression"])
def test_abstained_histories_do_not_supply_comparisons(failure):
    raw = example()
    if failure == "malformed":
        raw["messages"][-1]["content"] = raw["result"] = '{"root_causes": ['
        assert tool_localization.supplement(raw)["hits"]
    elif failure == "response_after_final":
        raw["messages"].append(raw["messages"].pop(3))
    else:
        raw["num_compactions"] = 1
    assert _audit(raw) == {"state": "abstain", "rows": []}


@pytest.mark.parametrize(
    "old,new",
    [
        ("2025-01-01T00:01:03Z", "2025-01-01T00:01:04Z"),
        ("Matched: 1 logs", "Matched: 0 logs"),
        ("Showing all 1 logs", "Showing all 2 logs"),
        ("Current and previous container logs", "Unknown source"),
        ("Time Context:", "Unknown:"),
    ],
)
def test_equal_archive_and_reply_must_still_agree_with_the_window_and_visible_counts(old, new):
    raw = example()
    message = raw["messages"][3]
    saved = raw["tool_calls"][1]["result"]
    before = saved["data"]
    assert before.count(old) == 1
    saved["data"] = before.replace(old, new)
    message["content"] = message["content"].replace(before, saved["data"])
    assert _one(raw)["status"] == "unseen"
