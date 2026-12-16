"""A linked no_data result is not sufficient to withdraw a service exclusion."""

import json
from copy import deepcopy

import pytest
from test_log_stages import page, record
from test_trajectory_evidence import exclusion
from test_trajectory_review import ARGS, log_trace, two_empty

from scripts import trajectory_cost, trajectory_timeline
from triage import log_stages, reply_review, reviewer, trajectory


def _page(total=3, **kwargs):
    return page(total=total, **{**ARGS, **kwargs})


def _record(*pages):
    raw = record(*pages)
    for call, (_, body) in zip(raw["tool_calls"], pages, strict=True):
        call["result"]["data"] = body
    return raw


@pytest.mark.parametrize("total", [0, 1, 100000])
@pytest.mark.parametrize("omit", [None, "exclude_filter"])
def test_verified_empty_footer_or_legacy_sentinel_can_be_used(total, omit):
    args, body = _page(total)
    if omit:
        args.pop(omit)
    raw = _record((args, body), (args, body.replace("\n", "\r\n")))
    trace = exclusion(raw, "reopen")
    assert reply_review.inspect(raw, trace) is None
    exclusion(two_empty(), "reopen")


def _defect(name):
    args, body = _page()
    if name == "blank":
        return args, "\n \t "
    if name == "multi":
        return _page(multi=True)
    if name == "unrecognized":
        return args, "\nunknown body"
    if name == "payload":
        return args, "\n[shippingservice-x/server] private text" + body
    if name == "double":
        return args, body + body
    before, after = {
        "pod": ("shippingservice-x", "paymentservice-x"),
        "namespace": ("Namespace: boutique", "Namespace: another"),
        "sidecar": ("- Log time range", "- Container: log-shipper\n- Log time range"),
        "source": ("Current and previous container logs", "Previous container logs"),
        "time": ("-60 (UTC)", "-30 (UTC)"),
        "rows": ("Showing all 0", "Showing all 1"),
        "count": ("before filtering: 3", "before filtering: 0"),
        "end": ("now (UTC)", "2026-01-01T00:00:00Z (UTC)"),
        "filter": ("Display:", "Filtering Applied:\nDisplay:"),
        "label": ("No logs found for this pod", "No logs matched your filters"),
        "trailer": ("No logs found for this pod", "No logs found for this pod\n- Pod: another"),
    }[name]
    assert body.count(before) == 1
    return args, body.replace(before, after)


@pytest.mark.parametrize("i", [0, 1])
@pytest.mark.parametrize(
    "name",
    [
        "blank",
        "unrecognized",
        "payload",
        "double",
        "pod",
        "namespace",
        "sidecar",
        "multi",
        "source",
        "time",
        "rows",
        "count",
        "end",
        "filter",
        "label",
        "trailer",
    ],
)
def test_archive_matching_visible_content_cannot_override_the_footer(name, i):
    parts = [_page(), _page()]
    parts[i] = _defect(name)
    raw = _record(*parts)
    untouched = deepcopy(raw)
    trace = exclusion(raw)
    assert raw == untouched
    assert [(e["turn"], e["visible_from"]) for e in trace["events"]] == [(1, 2), (2, 3)]
    note = reply_review.inspect(raw, trace)
    assert [(row["call"], row["reason"]) for row in note["rows"]] == [
        (i + 1, "multiple_containers" if name == "multi" else "empty_page")
    ]
    if name == "multi":
        # Aggregated counts are still usable for a different question.
        assert log_stages.inspect(raw, trace)["rows"][i]["multiple_containers"] is True


@pytest.mark.parametrize("body", ["", "empty", "No logs for another service", "No logs\nprevious", "error"])
def test_no_free_text_fallback_without_a_wrapper(body):
    bad = ("no_data", ARGS, body)
    exclusion(log_trace([bad], [bad]))


@pytest.mark.parametrize(
    "field,value",
    [
        ("previous", 0),
        ("previous_logs", []),
        ("all_containers", ""),
        ("limit", "25"),
        ("pod_name", "shippingservice-x/other"),
        ("start_time", -60),
    ],
)
def test_ill_typed_or_ambiguous_request_never_uses_a_short_legacy_body(field, value):
    exclusion(two_empty(**{field: value}))


def test_permission_is_rechecked_and_conflicting_reply_is_localized(tmp_path):
    raw = _record(_page(), _page())
    task = reviewer.packet(trajectory.review(raw), "ticket")
    edit = {"finding": 0, "calls": [1, 2], "decision": "reopen"}
    reply = {"digest": task["digest"], "edits": [edit]}
    assert reviewer.candidate(raw, task, reply)["state"] == "proposed"
    changed = _record(_page(), _defect("pod"))
    with pytest.raises(ValueError):
        reviewer.candidate(changed, task, reply)
    dest = tmp_path / trajectory_cost.FILES[0]
    dest.write_text(json.dumps(changed), encoding="utf8")
    timeline = trajectory_timeline.collect(dest)
    (item,) = [f for f in timeline["runs"][0]["findings"] if f["code"] == "tool_reply"]
    assert item["focus_turn"] == 3 and item["calls"] == [2] and item["action"] == "check"
    assert "paymentservice-x" not in json.dumps(timeline)
