"""Post-run retry controls require both original observations and later usable log lines."""

import json
from copy import deepcopy

import pytest
from test_delayed_control import FAILED, SUCCESS, log_trace
from test_log_funnel import POD
from test_timeline_retry_order import retry_record
from test_trajectory_evidence import follow_up
from test_trajectory_review import ARGS, SECRET, trace, two_empty

from triage import log_retry, reply_review, trajectory
from triage.reviewer import packet, propose


def target(raw, layer, index):
    if layer == "message":
        return raw["messages"][2 * index + 1]
    tool = raw["tool_calls"][index]
    return tool if layer == "call" else tool["result"]


def checked(raw):
    saved = deepcopy(raw)
    report = trajectory.review(raw)
    assert raw == saved
    events = trajectory.normalize(raw)[1]
    assert events == trajectory.observation_events(raw)
    assert events == [{k: v for k, v in e.items() if k != "follow_up"} for e in report["events"]]
    assert not propose(packet(report, "synthetic"))["edits"]
    return report


def stopped(raw, original=1):
    view = checked(raw)
    failure = view["events"][original - 1]
    assert failure["follow_up"] is None and "retry_call" not in failure
    assert not any(f["code"] == "log_parameter_retry" for f in view["findings"])
    assert any(f["code"] == "literal_log_parameter" and f["calls"] == [original] for f in view["findings"])
    return view


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("layer", ["call", "result", "message"])
@pytest.mark.parametrize("error", [{"return_code": 1}, {"return_code": False}, {"error": SECRET}])
def test_conflict_on_either_end_blocks_only_the_pair(index, layer, error):
    raw = retry_record(False)
    target(raw, layer, index).update(error)
    view = stopped(raw)
    assert len(view["events"]) == 2 and view["turns"] == 3
    assert [e["status"] for e in view["events"]] == ["no_data", "success"]
    assert (view["events"][0].get("before_zero_match") == 20) == bool(index)
    assert reply_review.inspect(raw, view)["rows"][0]["reason"] == "status"


@pytest.mark.parametrize("layer", ["message", "call"])
@pytest.mark.parametrize("index", [0, 1])
def test_explicit_outer_status_is_required_to_agree(layer, index):
    raw = retry_record(False)
    target(raw, layer, index)["status"] = "success" if index == 0 else "no_data"
    stopped(raw)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "change", ["return_id", "echo", "saved_body", "saved_params", "repeat", "other_pod", "window", "total"]
)
def test_archive_order_does_not_rescue_a_conflict(reverse, change):
    raw = retry_record(False)
    msg = target(raw, "message", 1)
    result = target(raw, "result", 1)
    old = msg["content"]
    if change == "return_id":
        msg["content"] = old.replace('"1"', '"0"', 1)
    elif change == "echo":
        msg["content"] = old.replace(POD, "cartservice-z", 1)
    elif change == "saved_body":
        result["data"] = SECRET
    elif change == "saved_params":
        result["params"] = {"pod_name": "cartservice-z"}
    else:
        body = result["data"]
        updated = {
            "repeat": log_retry.REPEAT_TEXT + ":\n\n",
            "other_pod": body.replace(POD, "cartservice-z"),
            "window": body.replace("-60 (UTC)", "-15 (UTC)"),
            "total": body.replace("Showing all 1 logs", "Showing all 3 logs"),
        }[change]
        assert updated != body and body in old
        msg["content"] = old.replace(body, updated)
        result["data"] = updated
    assert old != msg["content"] or change.startswith("saved")
    if reverse:
        raw["tool_calls"].reverse()
    view = stopped(raw, 2 if reverse else 1)
    assert SECRET not in json.dumps(view)


@pytest.mark.parametrize("layer", ["call", "result", "message"])
@pytest.mark.parametrize("error", [{"return_code": 7}, {"error": SECRET}])
def test_unusable_page_cannot_suppress_original_exclusion_review(layer, error):
    raw = follow_up()
    target(raw, layer, 1).update(error)
    view = checked(raw)
    assert view["events"][0]["follow_up"] is None
    (item,) = view["findings"]
    assert item["code"] == "empty_logs_exclusion" and item["action"] == "check" and item["calls"] == [1]


@pytest.mark.parametrize("body", ["No logs", log_retry.REPEAT_TEXT, log_retry.REPEAT_TEXT + ":\n\n"])
def test_empty_or_refusal_text_cannot_supply_log_lines(body):
    raw = log_trace([FAILED], [("success", ARGS, body)])
    stopped(raw)
    no_data = ("no_data", ARGS, "No logs")
    view = checked(log_trace([no_data], [("success", ARGS, body)]))
    assert any(f["code"] == "empty_logs_exclusion" for f in view["findings"])


def test_a_third_conflicted_return_cannot_enable_a_destructive_edit():
    raw = two_empty()
    augmented = log_trace([FAILED], [FAILED], [SUCCESS])
    raw["messages"][-1:-1] = augmented["messages"][-3:-1]
    raw["tool_calls"].append(augmented["tool_calls"][-1])
    raw["messages"][-2]["return_code"] = 1
    view = checked(raw)
    assert len(view["events"]) == 3
    assert [e["follow_up"] for e in view["events"][:2]] == [None, None]
    assert view["findings"][0]["action"] == "check"


def test_ignore_conflicting_early_result_but_keep_a_later_matching_control():
    raw = log_trace([FAILED], [SUCCESS], [SUCCESS])
    raw["messages"][3]["return_code"] = 3
    view = checked(raw)
    first = view["events"][0]
    assert first["follow_up"] == first["retry_call"] == 3
    assert first["retry_visible_from"] == 4


def test_conflicting_legacy_archive_is_not_a_control():
    raw = trace()
    view = checked(raw)
    assert view["events"][0]["follow_up"] is None
    assert view["events"][2]["follow_up"] is None
    assert not view["events"][1]["signals"]


def test_tool_error_cannot_be_paired_when_the_message_reports_success():
    raw = log_trace([("error", FAILED[1], "rejected")], [SUCCESS])
    raw["messages"][1]["status"] = "success"
    stopped(raw)


def test_conflicting_archive_blocks_only_post_run_comparison_and_keeps_visible_counts():
    from triage import turn_replay

    raw = retry_record(False)
    before = checked(raw)
    target(raw, "result", 0)["data"] = SECRET
    after = stopped(raw)
    assert before["events"][0]["before_zero_match"] == 20
    assert "before_zero_match" not in after["events"][0]
    replay = turn_replay.project(raw, after)
    assert replay["events"][0]["before_zero_match"] == 20


@pytest.mark.parametrize("field", ["pod", "clock", "total"])
def test_an_empty_result_with_an_unrelated_footer_cannot_support_a_retry(field):
    raw = retry_record(False)
    msg = target(raw, "message", 0)
    result = target(raw, "result", 0)
    old = result["data"]
    new = {
        "pod": old.replace(POD, "cartservice-z"),
        "clock": old.replace("-60 (UTC)", "-12 (UTC)"),
        "total": old.replace("Matched: 0 logs", "Matched: 1 logs"),
    }[field]
    assert old != new
    msg["content"] = msg["content"].replace(old, new)
    result["data"] = new
    trace = stopped(raw)
    assert "before_zero_match" not in trace["events"][0]
    assert reply_review.inspect(raw, trace)["rows"][0]["reason"] == "empty_page"
