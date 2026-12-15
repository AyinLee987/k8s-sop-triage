"""Synthetic-only tests. Assertions use assistant turns, not raw call-array order or client clocks."""

import copy
import json

import pytest

from scripts import log_window_eval
from triage.log_window import GUIDE, _app_time, _ns, audit, visible_findings

PREFIX = "2026-01-01T00:00:"
START = PREFIX + "00.510000001Z"
END = PREFIX + "00.810000001Z"
LEFT = PREFIX + "00Z"
RIGHT = PREFIX + "01Z"
WHEN = PREFIX + "15Z"
LINE = json.dumps({"timestamp": START, "message": "private body", "value": "hidden"})
POD = "frontend-never-export"
TOOL = "fetch_pod_logs"


def query(start=START, end=END, lines=(), *, executed=WHEN, overrides=None):
    args = {
        "namespace": "boutique",
        "pod_name": POD,
        "filter": "private filter",
        "exclude_filter": None,
        "limit": 20,
        "start_time": start,
        "end_time": end,
    }
    args.update(overrides or {})
    marker = "=" * 80
    footer = [
        marker,
        "LOG QUERY METADATA",
        marker,
        "Time Context:",
        f"- Query executed at: {executed} (UTC)",
        "Query Parameters:",
        f"- Pod: {args['pod_name']}",
        f"- Namespace: {args['namespace']}",
        "- Log source: Current and previous container logs",
        f"- Log time range: {start} (UTC) to {end} (UTC) (less than 1 minute)",
        "Total logs found before filtering: 10,000",
        f"Display: Showing all {len(lines)} filtered logs",
        marker,
    ]
    return args, "\n".join([*lines, *footer]), "success" if lines else "no_data"


def trace(*turns):
    messages = []
    calls = []
    for turn in turns:
        requests = []
        messages.append({"role": "assistant", "tool_calls": requests})
        for params, body, status in turn:
            key = f"hidden-{len(calls)}"
            requests.append({"id": key, "function": {"name": TOOL, "arguments": json.dumps(params)}})
            messages.append({"role": "tool", "content": body, "tool_call_id": key})
            calls.append({"tool_name": TOOL, "tool_call_id": key, "result": {"status": status}})
    messages.append({"role": "assistant", "content": "{}"})
    return {"messages": messages, "tool_calls": calls, "result": "{}"}


def test_window_control_is_separate_and_only_visible_later():
    earlier = query(LEFT, RIGHT, [LINE], overrides={"filter": "other"})
    control = query(LEFT, RIGHT, [LINE, json.dumps({"timestamp": END})], executed=PREFIX + "16Z")
    original = trace([earlier], [query()], [control])
    before = copy.deepcopy(original)
    result = audit(original)
    assert original == before
    assert result["state"] == "ok"
    assert visible_findings(result, 2) == []
    [finding] = visible_findings(result, 3)
    assert finding["code"] == "same_second_empty" and finding["calls"] == [2, 1]
    assert finding["evidence"] == {"prior_distinct_lines": 1}
    assert finding["duration_ns"] == 300_000_000
    assert visible_findings(audit(trace([earlier], [query()])), 3) == [finding]
    assert visible_findings(result, 4) == result["findings"]
    match = result["findings"][1]
    assert match["code"] == "wider_window_control" and match["calls"] == [2, 3]
    assert match["evidence"] == {"distinct_lines": 1, "already_visible": 1, "wider_duration_ns": 10**9}
    assert all(f["action"] == "check" and f["code"] in GUIDE for f in result["findings"])
    assert not any(
        token in json.dumps(result) for token in ("2026", "private", "hidden", POD, "UTC", "filter")
    )
    with pytest.raises(ValueError):
        visible_findings(result, True)


def test_parallel_calls_and_delayed_response_do_not_make_a_retry_or_prior_evidence():
    wide = query(LEFT, RIGHT, [LINE])
    [empty] = audit(trace([wide, query(), wide]))["findings"]
    assert empty["calls"] == [2] and empty["evidence"]["prior_distinct_lines"] == 0
    record = trace([query()], [wide])
    record["messages"].insert(3, record["messages"].pop(1))
    record["tool_calls"].reverse()
    [empty] = audit(record)["findings"]
    assert empty["calls"] == [2] and empty["visible_from"] == 3


@pytest.mark.parametrize(
    "overrides",
    [
        {"filter": "other"},
        {"exclude_filter": ""},
        {"limit": 19},
        {"other_extension": 1},
        {"pod_name": "frontend-other"},
        {"namespace": "other"},
        {"limit": True},
        {"filter": {"not": "text"}},
        {"exclude_filter": "null"},
    ],
)
def test_only_time_bounds_may_change(overrides):
    result = audit(trace([query()], [query(LEFT, RIGHT, [LINE], overrides=overrides)]))
    assert [f["code"] for f in result["findings"]] == ["same_second_empty"]


def test_full_containment_real_hits_and_utc_order_required():
    outside = json.dumps({"timestamp": END})
    for q in (
        query(LEFT, PREFIX + "00.8Z", [LINE]),
        query(LEFT, RIGHT, [outside]),
        query(LEFT, RIGHT, [LINE], executed=PREFIX + "12Z"),
        query(START, END, [LINE]),
        query(LEFT, RIGHT, ["not a timestamp"]),
    ):
        result = audit(trace([query()], [q]))
        assert [f["code"] for f in result["findings"]] == ["same_second_empty"]


def test_clock_precision_and_explicit_timezone():
    assert _ns(START) == _ns("2026-01-01T08:00:00.510000001+08:00")
    assert _ns(START) == _ns("2025-12-31T19:00:00.510000001-05:00")
    assert _ns(RIGHT) - _ns(PREFIX + "00.999999999Z") == 1
    for suffix in ("00", "00-00:00", "00+15:00", "00+02:65", "60Z", "00.1234567890Z"):
        assert _ns(PREFIX + suffix) is None
    params, body, status = query()
    params["start_time"] = "2026-01-01T08:00:00.510000001+08:00"
    [finding] = audit(trace([(params, body, status)]))["findings"]
    assert finding["duration_ns"] == 300_000_000


def test_application_time_is_not_a_container_timestamp_or_arbitrary_quoted_timestamp():
    raw = int(_ns(LEFT) // 10**6)
    ms = json.dumps({"time": raw})
    assert _app_time(ms, "currencyservice") == _ns(LEFT)
    assert _app_time(ms, "frontend") is None
    for line in (
        f"{LEFT} {LINE}",
        json.dumps({"message": START}),
        json.dumps({"time": raw, "timestamp": START}),
        '{"timestamp":"' + START + '","timestamp":"' + END + '"}',
        json.dumps({"time": True}),
    ):
        assert _app_time(line, "currencyservice") is None
    lines = [json.dumps({"time": raw + i}) for i in range(3)]
    overrides = {"pod_name": "currencyservice-pod"}
    [finding] = audit(trace([query(lines=lines, overrides=overrides)]))["findings"]
    assert finding["code"] == "app_time_outside" and finding["evidence"] == {"app_timed_lines": 3}
    for page in (lines[:2], lines + [LINE], lines + ["unparseable"]):
        assert not audit(trace([query(lines=page, overrides=overrides)]))["findings"]


@pytest.mark.parametrize(
    "first,second",
    [
        (START, LEFT),
        (END, END),
        (LEFT, RIGHT),
        (PREFIX + "00.9Z", RIGHT),
        (LEFT, START.rstrip("Z")),
        (START, PREFIX + "16Z"),
    ],
)
def test_other_windows_are_not_same_second_empties(first, second):
    assert not audit(trace([query(first, second)]))["findings"]


@pytest.mark.parametrize(
    "old,new",
    [
        (POD, "another-pod"),
        (END, RIGHT),
        ("10,000", "0"),
        ("10,000", "1,,0"),
        ("0 filtered logs", "2 filtered logs"),
        ("Current and previous container logs", "Unknown"),
        ("LOG QUERY METADATA", "bad"),
        (WHEN, PREFIX + "15+08:00"),
    ],
)
def test_bad_or_inconsistent_metadata_never_drives_a_finding(old, new):
    args, body, status = query()
    assert old in body
    record = trace([(args, body.replace(old, new), status)])
    assert not audit(record)["findings"]


def test_incomplete_links_abstain_and_fixture_cli_is_fixed(monkeypatch, tmp_path, capsys):
    record = trace([query()])
    record["messages"][1]["tool_call_id"] = "missing"
    assert audit(record) == {"state": "abstain", "counts": {}, "findings": []}
    assert set(log_window_eval.NAMES) == {
        f"FL{i:02d}-r{j}" for i in (2, 3, 4, 5, 6, 7, 9, 10) for j in (1, 2, 3)
    }
    monkeypatch.setattr(log_window_eval, "LEARN", tmp_path)
    for name in log_window_eval.NAMES:
        (tmp_path / f"{name}.json").write_text(json.dumps(trace([query()])), encoding="utf8")
    (tmp_path / "ignored.json").write_text("not an input", encoding="utf8")
    log_window_eval.main([])
    summary = json.loads(capsys.readouterr().out)
    assert summary["flagged_runs"] == 24 and "local_findings" not in summary
    assert len(log_window_eval.evaluate(True)["local_findings"]) == 24
