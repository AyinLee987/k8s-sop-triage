"""Handmade Holmes success pages. No saved logs or tool runtime."""

import json
from copy import deepcopy

import pytest
from test_trajectory_review import log_trace

from triage.log_funnel import pages
from triage.trajectory import review

BAR = "=" * 80
INCLUDE = "private-pattern"
POD = "frontend-test-private"
STAMP = "2026-01-01T00:00:00Z"


def page(
    *,
    total=1200,
    matched=120,
    excluded=8,
    available=32,
    include=INCLUDE,
    exclude="null",
    limit=1,
    window=True,
):
    params = {
        "namespace": "boutique",
        "pod_name": POD,
        "filter": include,
        "exclude_filter": exclude,
        "limit": limit,
        "start_time": "-60" if window else None,
        "end_time": None,
    }
    shown = min(limit or available, available)
    lines = [
        *(json.dumps({"message": INCLUDE, "sequence": i}) for i in range(shown)),
        BAR,
        "LOG QUERY METADATA",
        BAR,
        "Time Context:",
        f"- Query executed at: {STAMP} (UTC)",
        "",
        "Query Parameters:",
        f"- Pod: {POD}",
        "- Namespace: boutique",
        "- Log source: Current and previous container logs",
    ]
    if window:
        lines += ["- Log time range: -60 (UTC) to now (UTC)", "  Started: 1 minute before end time"]
    else:
        lines.append("- Log time range: None (fetching logs available via `kubectl logs`)")
    lines += ["", f"Total logs found before filtering: {total:,}"]
    if include or exclude:
        lines += ["", "Filtering Applied:"]
    if include:
        lines += [
            f"  1. Include filter: '{include}'",
            f"     → Matched: {matched:,} logs ({matched / total * 100:.1f}% of total)",
        ]
    if exclude:
        lines += [
            "",
            f"  2. Exclude filter: '{exclude}'",
            f"     → Excluded: {excluded:,} logs",
            f"     → Remaining: {available:,} logs",
        ]
    if shown < available:
        lines += [
            "",
            f"Display: Showing latest {shown:,} of {available:,} filtered logs ({available - shown:,} omitted)",
            "",
            "⚠️  Hit display limit! Suggestions:",
            "  - Add exclude_filter to remove noise: exclude_filter='<pattern1>|<pattern2>|<pattern3>'",
            "  - Narrow time range to see fewer logs",
            "  - Use more specific filter: filter='<term1>.*<term2>|<exact-phrase>'",
        ]
    else:
        lines.append(f"Display: Showing all {shown:,} " + ("filtered " if shown < total else "") + "logs")
    return params, "\n".join(lines + [BAR])


def record(*inputs):
    raw = log_trace([("success", args, text) for args, text in inputs])
    for call, (args, text) in zip(raw["tool_calls"], inputs, strict=True):
        call["result"].update(data=text, params=deepcopy(args))
    return raw


def test_distinguish_include_exclude_window_and_display_in_call_order():
    # Tool messages arrive backwards. The exclusion counter precedes time,
    # but 'Remaining' already incorporates the time check.
    raw = record(page(), page(total=7, matched=7, exclude=None, available=7, limit=None))
    trace = review(raw)
    original = deepcopy((raw, trace))
    assert pages(raw, trace) == [
        {
            "call": 1,
            "visible_from": 2,
            "total": 1200,
            "matched": 120,
            "available": 32,
            "shown": 1,
            "omitted": 31,
            "has_exclude": True,
        },
        {
            "call": 2,
            "visible_from": 2,
            "total": 7,
            "matched": 7,
            "available": 7,
            "shown": 7,
            "omitted": 0,
            "has_exclude": False,
        },
    ]
    assert original == (raw, trace)


def test_visible_parameter_echo_and_metadata_must_identify_the_same_call():
    args, text = page()
    raw = record((args, text))
    metadata = {"tool_name": "fetch_pod_logs", "tool_call_id": "0"}
    content = (
        "Params used for the tool call: "
        + json.dumps(args)
        + ". The tool call output follows on the next line.\n"
        + "tool_call_metadata="
        + json.dumps(metadata)
        + "\n"
        + text
    )
    reply = raw["messages"][1]
    reply["content"] = content
    assert len(pages(raw, review(raw))) == 1
    for altered in (
        content.replace(INCLUDE, "other", 1),
        content.replace('"tool_call_id": "0"', '"tool_call_id": "wrong"'),
    ):
        reply["content"] = altered
        assert pages(raw, review(raw)) == []


@pytest.mark.parametrize(
    ("options", "matched", "available"),
    [
        ({"exclude": None}, 120, 32),
        ({"include": None}, 1200, 32),
        ({"include": None, "exclude": None}, 1200, 32),
        ({"window": False, "available": 112}, 120, 112),
        ({"window": False, "include": None, "exclude": None, "total": 2, "available": 2, "limit": 3}, 2, 2),
    ],
)
def test_absent_stages_are_identity_operations(options, matched, available):
    raw = record(page(**options))
    (row,) = pages(raw, review(raw))
    assert (row["matched"], row["available"]) == (matched, available)
    assert row["has_exclude"] is bool(options.get("exclude", True))
    assert all(type(v) is int for k, v in row.items() if k != "has_exclude")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Include filter: 'private-pattern'", "Include filter: 'other'"),
        ("Exclude filter: 'null'", "Exclude filter: 'other'"),
        ("10.0% of total", "10.1% of total"),
        ("Matched: 120", "Matched: 1,20"),
        ("     → Excluded: 8 logs", "     → Excluded: 8 logs\n     → Excluded: 8 logs"),
        ("Remaining: 32", "Remaining: 112"),
        ("Filtering Applied:", "Filtering Applied:\n  ⚠️  Filter 'private-pattern' is not valid regex"),
        ("Filtering Applied:", "Filtering Applied:\n  1. Include filter: 'private-pattern'"),
        ("Display:", "     → Matched: 120 logs (10.0% of total)\nDisplay:"),
        ("31 omitted", "30 omitted"),
        ("⚠️  Hit display", "     → Remaining: 32 logs\n⚠️  Hit display"),
        ("-60 (UTC)", "-90 (UTC)"),
        ("- Pod: frontend", "- Pod: other"),
        ("- Log source:", "- Container(s): Multiple containers\n- Log source:"),
    ],
)
def test_changed_metadata_excludes_just_the_affected_call(old, new):
    args, text = page()
    assert old in text
    raw = record((args, text.replace(old, new)), page())
    assert [r["call"] for r in pages(raw, review(raw))] == [2]


@pytest.mark.parametrize(
    "options",
    [{"matched": 1201}, {"excluded": 89}, {"window": False}, {"exclude": INCLUDE}],
)
def test_impossible_funnel(options):
    raw = record(page(**options))
    assert pages(raw, review(raw)) == []


@pytest.mark.parametrize("damage", ["params", "archive", "limit", "trace", "empty", "untrusted"])
def test_checked_against_query_archive_and_review(damage):
    args, text = page()
    if damage == "limit":
        args["limit"] = 2
    raw = record((args, text))
    trace = review(raw)
    result = raw["tool_calls"][0]["result"]
    if damage == "params":
        result["params"]["limit"] = True
    elif damage == "archive":
        result["data"] = text.replace("sequence", "changed")
    elif damage == "trace":
        trace["events"][0]["visible_from"] += 1
    elif damage == "empty":
        result["status"] = "no_data"
        trace = review(raw)
    elif damage == "untrusted":
        trace["state"] = "abstain"
    assert pages(raw, trace) == []
