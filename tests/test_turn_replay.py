"""Decision-time projections use synthetic messages only."""

import json
from copy import deepcopy

import pytest
from test_log_stages import page, record
from test_query_visibility import ERRORS, _record
from test_trajectory_review import metric, sidecar_log, sidecar_record

from triage import trajectory, turn_replay


def project(raw):
    trace = trajectory.review(raw)
    before = deepcopy((raw, trace))
    result = turn_replay.project(raw, trace)
    assert before == (raw, trace)
    assert result["available"]
    return result["events"]


def wrap(raw, index):
    req, reply = raw["messages"][2 * index : 2 * index + 2]
    params = req["tool_calls"][0]["function"]["arguments"]
    meta = {"tool_call_id": reply["tool_call_id"], "tool_name": reply["name"]}
    reply["content"] = (
        f"Params used for the tool call: {params}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}\n{reply['content']}"
    )


def empty():
    return record(page(13, 0, filter="null", exclude_filter=None))


def test_visible_log_facts_ignore_archive_and_review_annotations():
    raw = empty()
    (event,) = project(raw)
    assert event == {
        "call": 1,
        "turn": 1,
        "visible_from": 2,
        "tool": "fetch_pod_logs",
        "response": "verified",
        "service": "frontend",
        "target": 1,
        "start_s": -60,
        "open_end": True,
        "filtered": True,
        "literal_null": ["filter"],
        "before_zero_match": 13,
        "empty": {"total": 13, "include": True, "matched": 0, "exclude": False, "excluded": 0},
    }
    raw["tool_calls"][0].update(
        error="private error",
        return_code=7,
        result={
            "status": "error",
            "params": {"filter": "private"},
            "data": "private archive",
        },
    )
    trace = trajectory.review(raw)
    trace["events"][0].update(target=999, service="private", follow_up=84, before_zero_match=888)
    assert turn_replay.project(raw, trace) == {"available": True, "events": [event]}


def parallel(pod):
    data = sidecar_record(metric(pod=pod, window=43), sidecar_log(), sidecar_log(pod_name="frontend-abc"))
    wrap(data, 0)
    messages = data["messages"]
    messages[0]["tool_calls"].extend(messages.pop(2)["tool_calls"])
    messages[1], messages[2] = messages[2], messages[1]
    return data


def test_identical_requests_do_not_reveal_a_parallel_metrics_result():
    first, changed = parallel("cartservice-abcdef-12345"), parallel("cartservice-private")
    assert first["messages"][:2] == changed["messages"][:2]
    first_events = project(first)
    assert first_events == project(changed)
    metrics, log, later = first_events
    assert metrics == {
        "call": 1,
        "turn": 1,
        "visible_from": 2,
        "tool": "boutique_pod_metrics",
        "requested_window_s": 15,
        "response": "verified",
        "window_s": 43,
    }
    assert log["turn"] == 1 and log["visible_from"] == 2 and log["target"] == 1
    assert later["target"] == 2
    assert log["response"] == "unverified"
    assert "synthetic-" not in json.dumps(first_events)
    # Archive order must be preserved, but must not change the target aliases.
    first["tool_calls"].reverse()
    reversed_events = project(first)
    assert [e["call"] for e in reversed_events] == [1, 2, 3]
    assert [e.get("target") for e in reversed_events] == [2, 1, None]


def test_query_facts_are_prefix_invariant_under_future_reply_or_report_changes():
    raw = _record("jq", ERRORS["jq"], header="full")
    original = project(raw)
    assert original[1]["query_facts"] == {"count": 0, "stderr": True}
    assert original[1]["visible_from"] == 3
    assert "query_facts" not in original[0]  # Only a bare legacy reply.
    raw["messages"][-2]["content"] = "tool_call_metadata={"
    raw["messages"][-1]["content"] = "different report"
    raw["tool_calls"][1]["result"] = {"data": "not visible", "status": "error"}
    changed = project(raw)
    assert changed[:2] == original[:2]
    assert changed[2]["response"] == "conflict"
    assert not any(s in json.dumps(changed) for s in ("NEVER_EXPORT", "Cannot index", "different report"))


@pytest.mark.parametrize("failure", ["id", "name", "echo", "return_code", "error", "header"])
def test_conflicting_log_metadata_withholds_all_numbers(failure):
    raw = empty()
    msg = raw["messages"][1]
    if failure == "id":
        msg["content"] = msg["content"].replace('"tool_call_id": "0"', '"tool_call_id": "9"')
    elif failure == "name":
        msg["content"] = msg["content"].replace('"fetch_pod_logs"', '"other"')
    elif failure == "echo":
        msg["content"] = msg["content"].replace("frontend-opaque-1", "frontend-other", 1)
    elif failure == "header":
        msg["content"] = msg["content"].replace("tool_call_metadata=", "tool_call_metadata=oops")
    else:
        msg[failure] = False if failure == "return_code" else "never emit me"
    (event,) = project(raw)
    assert event["response"] == "conflict"
    assert event["service"] == "frontend"
    assert "before_zero_match" not in event and "empty" not in event


def test_log_snippet_without_the_matching_footer_cannot_supply_an_empty_count():
    raw = empty()
    msg = raw["messages"][1]
    msg["content"] = msg["content"].split("LOG QUERY METADATA")[0] + (
        "\nTotal logs found before filtering: 999\nFiltering Applied:\n"
        "  1. Include filter: 'null'\n     → Matched: 0 logs"
    )
    (event,) = project(raw)
    assert event["response"] == "verified"  # The envelope matches, the footer does not.
    assert "before_zero_match" not in event and "empty" not in event


def test_query_facts_require_matching_scope_and_a_parseable_counter():
    raw = _record("table", header="full")
    assert project(raw)[1]["query_facts"] == {"count": 0, "stderr": False}
    msg = raw["messages"][3]
    original = msg["content"]
    for k, v in (('"count": 0', '"count": false'), ('"namespace": "boutique"', '"namespace": "other"')):
        head, query = original.rsplit("\n", 1)
        msg["content"] = head + "\n" + query.replace(k, v)
        assert "query_facts" not in project(raw)[1]


def test_wrong_metrics_id_cannot_supply_a_window():
    raw = parallel("cartservice-abcd")
    msg = raw["messages"][2]
    msg["content"] = msg["content"].replace("synthetic-1", "synthetic-2")
    event = project(raw)[0]
    assert event["requested_window_s"] == 15 and "window_s" not in event
    assert event["response"] == "conflict"


@pytest.mark.parametrize("status", ["success", "no_data", "error", "unknown", None, False, [], {}])
def test_metrics_window_requires_visible_success_even_with_valid_numbers(status):
    raw = parallel("cartservice-abcd")
    raw["messages"][2]["status"] = status
    event = project(raw)[0]
    assert event["requested_window_s"] == 15
    if status == "success":
        assert event["response"] == "verified" and event["window_s"] == 43
    else:
        assert event["response"] == "conflict" and "window_s" not in event


def test_hidden_metadata_cannot_replace_an_unusable_body():
    raw = empty()
    msg = raw["messages"][1]
    raw["tool_calls"][0]["result"]["data"] = msg["content"]
    msg["content"] = (
        msg["content"].split("tool_call_metadata=", 1)[0]
        + 'tool_call_metadata={"tool_name":"fetch_pod_logs","tool_call_id":"0"}'
    )
    (event,) = project(raw)
    assert event["response"] == "unverified"
    assert "empty" not in event and "before_zero_match" not in event


def test_unknown_tools_and_invalid_request_text_remain_private():
    raw = sidecar_record(("private_command", {"secret": "test"}, "hidden body"), sidecar_log())
    raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = '{"k":1,"k":2}'
    unknown, malformed = project(raw)
    assert unknown["tool"] == "unknown"
    assert malformed["invalid_arguments"] and "target" not in malformed
    assert "private_command" not in json.dumps([unknown, malformed])


def test_delayed_response_uses_the_next_decision_after_the_return():
    raw = sidecar_record()
    messages = raw["messages"]
    messages[1], messages[2] = messages[2], messages[1]
    raw["conversation_history"] = raw.pop("messages")
    assert [(e["turn"], e["visible_from"]) for e in project(raw)] == [(1, 3), (2, 3)]


@pytest.mark.parametrize(
    "key,value",
    [("num_compactions", 1), ("num_compactions", False), ("num_llm_calls", 3), ("num_llm_calls", 2.0)],
)
def test_unverifiable_trajectory_counters_disable_replay(key, value):
    raw = empty()
    trace = trajectory.review(raw)
    raw[key] = value
    assert turn_replay.project(raw, trace) == {"available": False}


@pytest.mark.parametrize("change", ["aliases", "extra", "before", "id", "coordinate", "role", "missing"])
def test_ambiguous_linkage_is_unavailable(change):
    raw = empty()
    trace = trajectory.review(raw)
    messages = raw["messages"]
    if change == "aliases":
        raw["conversation_history"] = deepcopy(messages)
        raw["conversation_history"][1]["content"] += " "
    elif change == "extra":
        messages.insert(2, deepcopy(messages[1]))
    elif change == "before":
        messages[0], messages[1] = messages[1], messages[0]
    elif change == "id":
        raw["tool_calls"][0]["tool_call_id"] = "other"
    elif change == "coordinate":
        trace["events"][0]["turn"] = True
    elif change == "role":
        messages[1]["role"] = "system"
    else:
        messages.pop(1)
    assert turn_replay.project(raw, trace) == {"available": False}


@pytest.mark.parametrize(
    "params",
    [
        {"window_seconds": 0},
        {"window_seconds": False},
        {"window_seconds": 15, "namespace": "another-scope"},
        {"window_seconds": "15"},
    ],
)
def test_visible_metrics_window_requires_a_supported_request(params):
    name, _, body = metric(window=75, requested=15)
    raw = sidecar_record((name, params, body))
    wrap(raw, 0)
    (event,) = project(raw)
    assert event["response"] == "verified"
    assert "window_s" not in event
