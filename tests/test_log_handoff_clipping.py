"""Clipped displays remain unusable for selection totals and claim repairs."""

import json

import pytest
from test_log_handoff_pages import page, record

from triage import log_funnel, log_handoff, log_preview

_MARK = log_preview.TRUNCATION_PREFIX


def _clip(remaining=2, **opts):
    params, text = page(**{"limit": 4, **opts})
    body, footer = log_preview.split_output(text)
    tail = body.splitlines()
    return params, "\n".join([_MARK, *tail[len(tail) - remaining :], footer])


@pytest.mark.parametrize("kept", [0, 1, 2])
@pytest.mark.parametrize("cap", [4, None])
def test_delivery_gap_is_separate_from_the_display_limit_and_never_becomes_coverage(
    kept, cap
):
    params, text = _clip(kept, limit=cap)
    expected = cap or 32
    report = log_handoff.inspect(record(("success", (params, text))))
    (row,) = report["rows"]
    assert row["state"] == "unverified" and "losses" not in row and "shown" not in row
    assert row["clipping"] == {
        "selected": expected,
        "available": 32,
        "omitted": 32 - expected,
        "delivered": kept,
        "difference": expected - kept,
    }
    assert log_handoff.summary(report)["unverified"] == 1
    assert log_handoff.summary(report)["omitted"] == 0
    assert log_funnel.visible_totals(params, text) is None
    assert log_funnel.filtering(params, text) is None
    assert (
        log_funnel.clipped_display(params, text.replace("\n", "\r\n"))
        == row["clipping"]
    )
    display = log_handoff.markdown(report)
    assert f"声明展示 {expected} 行" in display and f"可见 {kept} 行" in display
    assert "private" not in display + json.dumps(report)


@pytest.mark.parametrize(
    "key",
    [
        "absent",
        "partial",
        "padded",
        "repeated",
        "ambiguous",
        "extra",
        "duplicate",
        "source",
        "echo",
        "counter",
        "cap",
        "footer",
        "unscoped",
        "foreign",
        "multiline",
        "blank",
    ],
)
def test_marker_alone_cannot_establish_a_discrepancy(key):
    params, text = _clip()
    if key == "absent":
        text = text.replace(_MARK, "")
    if key == "partial":
        text = text.replace(_MARK, _MARK[:-2])
    if key == "padded":
        text = text.replace(_MARK, _MARK + " other")
    if key == "repeated":
        text = _MARK + "\n" + text
    if key == "ambiguous":
        params, text = _clip(3)
    if key == "extra":
        params, text = _clip(4)
    if key == "duplicate":
        text = text.replace(
            "Display:", "Display: Showing all 4 filtered logs\nDisplay:"
        )
    if key == "source":
        text = text.replace(params["pod_name"], "frontend-other")
    if key == "echo":
        text = text.replace(
            "Include filter: 'private-pattern'", "Include filter: 'other'"
        )
    if key == "counter":
        text = text.replace("(28 omitted)", "(27 omitted)")
    if key == "cap":
        params["limit"] = 3
    if key == "footer":
        text = text[:-11]
    if key == "unscoped":
        params["start_time"] = None
    if key == "foreign":
        text = text.replace("Display:", "Container: other\nDisplay:")
    if key == "multiline":
        text = text.replace(_MARK + "\n", _MARK + "\nextra\vrow\n")
    if key == "blank":
        text = text.replace(_MARK + "\n", _MARK + "\n \n")
    assert log_funnel.clipped_display(params, text) is None


@pytest.mark.parametrize("bad", ["copy", "id", "status", "extra"])
def test_both_sides_must_bind_to_the_same_request(bad):
    raw = record(("success", _clip()))
    reply = raw["messages"][1]
    if bad == "copy":
        raw["tool_calls"][0]["result"]["data"] += "!"
    if bad == "id":
        reply["tool_call_id"] = "other"
    if bad == "status":
        reply["status"] = "no_data"
    if bad == "extra":
        reply["params"] = {}
    result = log_handoff.inspect(raw)
    assert not result or "clipping" not in result["rows"][0]
