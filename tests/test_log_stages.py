"""Empty log pages built in memory. Never depend on saved incidents."""

import copy
import json

import pytest
from test_trajectory_review import log_trace

from scripts.trajectory_review import prepare
from triage import log_stages as stages
from triage.reviewer import packet
from triage.trajectory import review

POD = "frontend-opaque-1"
TERM = "private-filter-term"
ARGS = {
    "namespace": "boutique",
    "pod_name": POD,
    "start_time": "-60",
    "end_time": None,
    "filter": TERM,
    "exclude_filter": "null",
    "limit": 10,
}
BAR = "=" * 80
STAMP = "2026-01-01T00:00:00Z"


def page(total=2000, matched=43, excluded=0, multi=False, **changes):
    args = {**ARGS, **changes}
    span = (
        f"{args['start_time']} (UTC) to {args['end_time'] or 'now'} (UTC) (1 minute)"
        if args["start_time"]
        else "None (fetching logs available via `kubectl logs`)"
    )
    lines = [
        "",
        BAR,
        "LOG QUERY METADATA",
        BAR,
        "Time Context:",
        f"- Query executed at: {STAMP} (UTC)",
        "",
        "Query Parameters:",
        f"- Pod: {args['pod_name']}",
        "- Namespace: boutique",
        "- Log source: Current and previous container logs",
        f"- Log time range: {span}",
    ]
    if args["start_time"] == "-60":
        lines.append("  Started: 1 minute before end time")
    if multi:
        lines.append("- Container(s): Multiple containers")
    lines += ["", f"Total logs found before filtering: {total:,}"]
    if args["filter"] or args["exclude_filter"]:
        lines += ["", "Filtering Applied:"]
    if args["filter"]:
        lines.extend(
            [
                f"  1. Include filter: '{args['filter']}'",
                f"     → Matched: {matched:,} logs ({matched / total * 100 if total else 0:.1f}% of total)",
            ]
        )
    if args["exclude_filter"]:
        lines += [
            "",
            f"  2. Exclude filter: '{args['exclude_filter']}'",
            f"     → Excluded: {excluded:,} logs",
            "     → Remaining: 0 logs",
        ]
    lines += [
        "",
        "Display: Showing all 0 " + ("filtered " if total else "") + "logs",
        "",
        "Result: No logs matched your filters"
        if args["filter"] and total
        else "Result: No logs found for this pod",
        BAR,
    ]
    return args, "\n".join(lines)


def record(*pages):
    turns = []
    for i, (args, body) in enumerate(pages):
        meta = {"tool_name": "fetch_pod_logs", "tool_call_id": str(i)}
        envelope = f"Params used for the tool call: {json.dumps(args)}. The tool call output follows on the next line.\n"
        content = envelope + "tool_call_metadata=" + json.dumps(meta) + body
        turns.append([("no_data", args, content)])
    raw = log_trace(*turns)
    for i, (args, _) in enumerate(pages):
        raw["messages"][2 * i + 1]["name"] = "fetch_pod_logs"
        raw["tool_calls"][i]["result"].update(params=copy.deepcopy(args), data="never-read-this")
    return raw


def test_empty_after_time_not_no_text_hits_or_a_faulty_exclusion():
    row = stages.parse_page(*page())
    assert row["stage"] == "time" and row["matched"] == row["outside"] == 43 and row["hint"] == "filters"
    assert row["literal_exclude"] and row["bounds"] == {
        "without_include": [0, 1957],
        "without_exclude": [0, 0],
        "without_window": [43, 43],
    }
    assert "没有删行" in stages.advice(row)
    row = stages.parse_page(*page(filter=None, exclude_filter=None))
    assert row["hint"] == "pod" and row["stage"] == "time" and row["outside"] == 2000
    row = stages.parse_page(*page(3, 2, 1))
    assert row["bounds"] == {"without_include": [0, 1], "without_exclude": [0, 1], "without_window": [1, 1]}


@pytest.mark.parametrize("matched", [0, 3])
def test_same_condition_always_eliminates_every_line(matched):
    row = stages.parse_page(*page(5, matched, matched, filter="null"))
    assert row["stage"] == ("include" if not matched else "exclude")
    assert row["identical"] and "相同" in stages.advice(row)
    assert '字符串 "null"' in stages.advice(row) and "本想留空" in stages.advice(row)
    assert row["bounds"]["without_window"] == [0, 0]
    assert not stages.parse_page(*page(5, 3, 2, filter="null"))


@pytest.mark.parametrize(("include", "exclude"), [(TERM, TERM), ("null", None), (None, "null"), (None, None)])
def test_only_two_literal_nulls_get_the_placeholder_check(include, exclude):
    row = stages.parse_page(*page(0, 0, 0, filter=include, exclude_filter=exclude))
    assert row
    text = stages.advice(row)
    assert "本想留空" not in text and TERM not in text


def test_zero_source_and_ordinary_filters():
    row = stages.parse_page(*page(0, 0, 0))
    assert row["stage"] == "source" and all(b == [0, 0] for b in row["bounds"].values())
    row = stages.parse_page(*page(13, 0, filter="null", exclude_filter=None))
    assert row["stage"] == "include" and "文本 null" in stages.advice(row)
    row = stages.parse_page(*page(20, 2, 2, start_time=None))
    assert row["stage"] == "exclude" and row["bounds"]["without_exclude"] == [2, 2]
    assert stages.parse_page(*page(3, 0, 0, start_time=None, exclude_filter=None))["bounds"][
        "without_include"
    ] == [3, 3]


@pytest.mark.parametrize(
    "change",
    [
        {"limit": True},
        {"limit": 0},
        {"limit": 2.0},
        {"limit": -1},
        {"limit": []},
        {"end_time": "null"},
        {"start_time": "2026-05-01T00:00:00Z"},
        {"pod_name": "abc"},
        {"namespace": "other"},
        {"filter": "bad\nline"},
        {"exclude_filter": 123},
        {"previous": True},
    ],
)
def test_ambiguous_input_scope_is_not_recovered(change):
    assert not stages.parse_page(*page(**change))


@pytest.mark.parametrize(
    "old,new",
    [
        ("2,000", "2,00"),
        ("2,000", "2001"),
        ("2,000", "02,000"),
        ("43 logs", "4,300 logs"),
        ("2.1%", "2.2%"),
        ("Excluded: 0", "Excluded: 44"),
        ("Matched: 43", "Matched: 40"),
        ("Remaining: 0", "Remaining: 1"),
        ("0 filtered", "1 filtered"),
        ("Showing all", "Showing latest"),
        ("No logs matched your filters", "No logs found for this pod"),
        (POD, POD + "x"),
        ("boutique", "other"),
        ("to now", "to yesterday"),
        ("-60 (UTC)", "-50 (UTC)"),
        (STAMP, "2026-99-10T00:00:00Z"),
        (TERM, "other"),
        ("  2. Exclude", "  ⚠️  invalid regex\n  2. Exclude"),
        ("Filtering Applied:", "Filtering Applied:\nFiltering Applied:"),
        ("null", "None"),
        ("Result:", "     → Remaining: 0 logs\nResult:"),
        ("Result:", ""),
        ("Total logs found", "- Container: other\nTotal logs found"),
        ("Time Context:", "Changed:"),
        ("Display:", "Display:\nDisplay:"),
    ],
)
def test_inconsistent_visible_counters_headers_and_echoes_are_not_evidence(old, new):
    args, text = page()
    assert old in text
    assert not stages.parse_page(args, text.replace(old, new))


@pytest.mark.parametrize(
    "change",
    [
        "source",
        "response",
        "id",
        "name",
        "role",
        "missing",
        "raw_status",
        "result_params",
        "error",
        "duplicate",
        "prefix",
    ],
)
def test_skip_unverifiable_call_even_if_hidden_payload_looks_complete(change):
    raw = record(page())
    req, reply = raw["messages"][:2]
    call = raw["tool_calls"][0]
    call["result"]["data"] = page()[1]
    if change == "source":
        req["tool_calls"][0]["function"]["arguments"] = json.dumps({**ARGS, "limit": 8})
    elif change == "response":
        reply["content"] = reply["content"].replace(TERM, "other", 1)
    elif change == "id":
        reply["content"] = reply["content"].replace('"0"', '"1"')
    elif change == "name":
        reply["name"] = "other"
    elif change == "role":
        reply["role"] = "assistant"
    elif change == "missing":
        reply["content"] = ""
    elif change == "raw_status":
        call["result"]["status"] = "error"
    elif change == "result_params":
        call["result"]["params"]["limit"] = None
    elif change == "error":
        call["result"]["error"] = "failure"
    elif change == "duplicate":
        reply["content"] += page()[1]
    else:
        reply["content"] = reply["content"].replace(BAR, "untrusted text\n" + BAR, 1)
    assert not stages.inspect(raw, review(raw))


def test_reversed_coordinates_private_table_only_and_no_hidden_field_dependency(tmp_path):
    raw = record(page(multi=True), page(4, 0, 0, filter="null"))
    raw["tool_calls"].reverse()
    initial = copy.deepcopy(raw)
    view = stages.inspect(raw, review(raw))
    assert [(r["call"], r["visible_from"]) for r in view["rows"]] == [(2, 2), (1, 3)]
    assert view["rows"][0]["multiple_containers"]
    assert initial == raw and not stages.markdown(None)
    src = tmp_path / "trace.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    out = tmp_path / "batch"
    assert prepare(src, out)["stages_notes"] == 1
    [p] = (out / "packets").glob("*.json")
    assert json.loads(p.read_bytes()) == packet(review(raw), p.stem)
    assert json.loads((out / "local" / p.stem / "stages.json").read_bytes()) == view
    text = (out / "local/stages.md").read_text(encoding="utf8")
    assert "多容器" in text and "0–1957" in text and "换时间窗仍为空" in text
    assert all(v not in text + json.dumps(view) for v in (POD, TERM, STAMP, "never-read-this"))


def test_broken_message_in_archive_declines_instead_of_raising():
    raw=record(page())
    raw["messages"].insert(0,None)
    assert stages.inspect(raw,review(raw)) is None
