"""Completion of the text filters is a prerequisite for a time-only check."""

import json

import pytest
from test_log_stages import BAR, page, record
from test_log_window import query
from test_turn_replay import project

from triage import log_stages, log_window, trajectory

PREFIX = "2025-12-31T23:59:59"
START = PREFIX + ".500Z"
END = PREFIX + ".830Z"


def short(matched=1, excluded=0, **kwargs):
    return page(3, matched, excluded, start_time=START, end_time=END, exclude_filter="other", **kwargs)


@pytest.mark.parametrize("matched, excluded", [(0, 0), (2, 2), (1, 0), (3, 2)])
def test_use_rows_surviving_both_text_tests(matched, excluded):
    raw = record(short(matched, excluded))
    (row,) = log_stages.inspect(raw, trajectory.review(raw))["rows"]
    result = log_window.audit(raw)
    assert result["counts"]["same_second_empty"] == 1
    assert row["bounds"]["without_window"] == [matched - excluded] * 2
    if matched == excluded:
        assert result["counts"]["same_second_blocked_before_time"] == 1
        assert not result["findings"]
    else:
        assert [f["code"] for f in result["findings"]] == ["same_second_empty"]


def test_a_later_real_hit_can_still_appear_on_a_new_snapshot():
    args, body = short(0)
    line = json.dumps({"timestamp": START})
    overrides = {k: v for k, v in args.items() if k not in ("start_time", "end_time")}
    params, text, status = query(PREFIX + "Z", "2026-01-01T00:00:00Z", [line], overrides=overrides)
    raw = record((args, body), (params, "\n" + text))
    raw["tool_calls"][1]["result"]["status"] = status
    data = log_window.audit(raw)
    assert not log_window.visible_findings(data, 2)
    (finding,) = log_window.visible_findings(data, 3)
    assert finding["code"] == "wider_window_control"
    assert finding["calls"] == [1, 2] and finding["evidence"]["distinct_lines"] == 1


@pytest.mark.parametrize(
    "extra",
    [
        "  - Pod: another",
        "  - Container(s): Multiple containers",
        "  - Namespace: other",
        "⚠️  Suggestions:",
        "  - Display: Showing all 1 filtered logs",
        "  - Matched: 0",
    ],
)
def test_foreign_metadata_in_a_hint_is_not_a_legacy_summary(extra):
    args, text = short()
    body = text.removesuffix(BAR) + extra + "\n" + BAR
    raw = record((args, body))
    assert not log_stages.parse_page(args, body)
    assert not log_window.audit(raw)["findings"]
    assert "empty" not in project(raw)[0]


@pytest.mark.parametrize(
    "extra",
    [
        {"error": "failure"},
        {"error": 0},
        {"return_code": True},
        {"return_code": 41},
        {"status": "error"},
        {"status": "unknown"},
        {"status": None},
        {"status": []},
    ],
)
def test_explicit_tool_failure_suppresses_all_three_consumers(extra):
    raw = record(short())
    raw["messages"][1].update(extra)
    assert not log_stages.inspect(raw, trajectory.review(raw))
    assert not log_window.audit(raw)["findings"]
    (event,) = project(raw)
    assert event["response"] == "conflict" and "empty" not in event


@pytest.mark.parametrize("status", ["success", "no_data"])
def test_only_retrospective_checks_can_compare_with_the_archive(status):
    raw = record(short())
    raw["messages"][1]["status"] = status
    assert raw["tool_calls"][0]["result"]["status"] == "no_data"
    assert bool(log_stages.inspect(raw, trajectory.review(raw))) is (status == "no_data")
    assert bool(log_window.audit(raw)["findings"]) is (status == "no_data")
    assert project(raw)[0]["empty"]["matched"] == 1


@pytest.mark.parametrize("field", ["id", "name", "echo", "saved", "percent", "truncated"])
def test_unbound_or_partial_page_is_not_a_reason_to_expand(field):
    raw = record(short())
    msg = raw["messages"][1]
    if field == "saved":
        raw["tool_calls"][0]["result"]["params"]["limit"] = 9
    elif field == "truncated":
        body, footer = msg["content"].split("Filtering Applied:")
        msg["content"] = body + "Display:" + footer.split("Display:")[1].split("Result:")[0] + BAR
    else:
        a, b = {
            "id": ('"0"', '"1"'),
            "name": ("fetch_pod_logs", "other"),
            "echo": ('"limit": 10', '"limit": 9'),
            "percent": ("33.3%", "44.4%"),
        }[field]
        assert a in msg["content"]
        msg["content"] = msg["content"].replace(a, b, 1)
    assert not log_window.audit(raw)["findings"]
    assert not log_stages.inspect(raw, trajectory.review(raw))
    if field == "saved":
        # The decision-local replay only sees the visible echo, never the archive.
        assert project(raw)[0]["empty"]["matched"] == 1
    else:
        assert "empty" not in project(raw)[0]
