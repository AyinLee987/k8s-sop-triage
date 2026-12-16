"""Exercise the paired experiment without a Holmes installation or any real log input."""

import json
from datetime import UTC

import pytest

from scripts import log_coverage_pair as pair
from triage import log_funnel


def _render(api, case):
    """Build a small visible page with the same synthetic clock and literal selection."""
    assert api == "synthetic" and case.window and not case.exclude
    params = {
        "pod_name": pair.stages.POD,
        "namespace": "boutique",
        "limit": case.limit,
        "filter": case.include,
        "exclude_filter": None,
        "start_time": pair.pinned._at(0),
        "end_time": pair.pinned._at(1000),
    }
    kept = [m for t, m in case.rows if 0 < t < 1000 and (not case.include or case.include in m)]
    body = [json.dumps({"message": m, "occurrence": 1}) for m in kept[-case.limit :]]
    bar = "=" * 80
    stamp = pair.stages._Clock.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        *body,
        bar,
        "LOG QUERY METADATA",
        bar,
        "Time Context:",
        f"- Query executed at: {stamp} (UTC)",
        "Query Parameters:",
        f"- Pod: {params['pod_name']}",
        "- Namespace: boutique",
        "- Log source: Current and previous container logs",
        f"- Log time range: {params['start_time']} (UTC) to {params['end_time']} (UTC)",
        "Total logs found before filtering: 2",
    ]
    if case.include:
        lines.extend(
            [
                "Filtering Applied:",
                f"  1. Include filter: '{case.include}'",
                "     → Matched: 1 logs (50.0% of total)",
                "Display: Showing all 1 filtered logs",
            ]
        )
    elif case.limit == 1:
        lines.append("Display: Showing latest 1 of 2 filtered logs (1 omitted)")
        lines.extend(log_funnel._HINTS)
    else:
        lines.append("Display: Showing all 2 logs")
    return params, "success", "\n".join([*lines, bar])


@pytest.fixture
def synthetic(monkeypatch):
    monkeypatch.setattr(pair.pinned, "_load", lambda source: "synthetic")
    monkeypatch.setattr(pair.stages, "render", _render)


def test_distinct_inputs_identical_investigations_and_opposite_recovery(synthetic, monkeypatch):
    captured = []
    build = pair._trace

    def capture(pages):
        record = build(pages)
        if len(pages) == 2:
            captured.append(record)
        return record

    monkeypatch.setattr(pair, "_trace", capture)
    clock = pair.stages._Clock
    result = pair.reproduce(None)
    assert pair.stages._Clock is clock
    assert result["synthetic"] and result["query_gap_s"] == 5 and result["window_ms"] == [0, 1000]
    assert result["pairs"].keys() == {"limit", "filter"}
    assert len(captured) == 4
    for i, name in enumerate(("limit", "filter")):
        left, right = captured[2 * i : 2 * i + 2]
        assert left == right and left is not right
        assert "synthetic error" not in json.dumps(left)
        a, b = [call["result"]["params"] for call in left["tool_calls"]]
        assert {key for key in a if a[key] != b[key]} == {name}
        assert "00:02:00Z" in left["messages"][1]["content"]
        assert "00:02:05Z" in left["messages"][3]["content"]
        item = result["pairs"][name]
        assert item["same_record"]
        assert item["pages"] == [
            {"total": 2, "shown": 1, "available": 2 - i, "omitted": 1 - i},
            {"total": 2, "shown": 2, "available": 2, "omitted": 0},
        ]
        assert item["truth"] == {
            "unchanged": {
                "unseen": 1,
                "recovered": 1,
                "missing": 0,
                "missing_errors": 0,
            },
            "replaced": {
                "unseen": 1,
                "recovered": 0,
                "missing": 1,
                "missing_errors": 1,
            },
        }
        assert item["first_only"] == {
            "prompt": True,
            "omitted": 1 - i,
            "draft": name == "limit",
            "comparison": None,
        }
        assert item["with_recheck"] == {
            "prompt": True,
            "omitted": 1 - i,
            "draft": False,
            "comparison": {
                "call": 2,
                "visible_from": 3,
                "shown": 2,
                "interval": "same",
                "includes_visible_text": True,
            },
        }
    text = json.dumps(result, ensure_ascii=False)
    for private in (
        "synthetic error",
        "synthetic normal",
        "heartbeat",
        pair.stages.POD,
        "日志无错误",
    ):
        assert private not in text


@pytest.mark.parametrize("defect", ["timing", "status", "body", "metadata"])
def test_mismatched_experiment_stops_before_review(synthetic, monkeypatch, defect):
    def changed(api, case):
        params, status, text = _render(api, case)
        if case.rows[0][1] == "synthetic error":
            if defect == "timing":
                text = text.replace("00:02:00Z", "00:02:01Z")
            elif defect == "status":
                status = "no_data"
            elif defect == "body":
                text = text.replace("synthetic heartbeat", "synthetic error")
            else:
                text = text.replace("Time Context:", "Different metadata:")
        return params, status, text

    monkeypatch.setattr(pair.stages, "render", changed)
    monkeypatch.setattr(pair, "_review", lambda raw: pytest.fail("reviewed a broken experiment"))
    with pytest.raises(ValueError):
        pair.reproduce(None)
