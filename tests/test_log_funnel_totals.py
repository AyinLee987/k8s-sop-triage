"""Only synthetic, visible Holmes pages. No saved logs or tool calls."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import BAR, INCLUDE, POD, STAMP, page, record
from test_log_stages import page as empty_page

from triage import log_funnel, log_pages, turn_replay
from triage.log_preview import split_output
from triage.trajectory import review

MULTI = "- Container(s): Multiple containers"
TOTAL = "Total logs found before filtering:"
STARTED = "  Started: 1 minute before end time"


def _multi(text):
    return text.replace(TOTAL, MULTI + "\n\n" + TOTAL)


@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_visible_reply_with_a_metadata_separator_exports_only_display_counts(
    multi, newline
):
    args, text = page(limit=2)
    if multi:
        text = _multi(text)
    meta = {"tool_name": "fetch_pod_logs", "tool_call_id": "private-id"}
    content = (
        f"Params used for the tool call: {json.dumps(args)}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}\n{text}"
    )
    msg = {
        "tool_call_id": meta["tool_call_id"],
        "name": meta["tool_name"],
        "content": content.replace("\n", newline),
    }
    state, body = turn_replay.visible_body(args, msg, msg["name"])
    assert state == "verified"
    original = deepcopy(args)
    assert log_funnel.visible_totals(args, body) == {
        "total": 1200,
        "shown": 2,
        "available": 32,
        "multiple_containers": multi,
    }
    assert args == original


def test_multi_container_marker_does_not_expand_existing_per_container_validators():
    args, text = page()
    text = _multi(text)
    body, footer = split_output(text)
    assert log_funnel.visible_totals(args, text)["multiple_containers"] is True
    assert log_pages._counts(args, body, footer) is None
    assert log_funnel._matched(args, footer, (1200, 1, 32, 31)) is None
    raw = record((args, text))
    assert log_funnel.pages(raw, review(raw)) == []


def test_untimed_non_frontend_page_without_filters_or_limit():
    args, text = page(
        window=False, total=3, include=None, exclude=None, available=3, limit=None
    )
    args["pod_name"] = "paymentservice-private"
    text = _multi(text.replace(POD, args["pod_name"]))
    assert log_funnel.visible_totals(args, text) == {
        "total": 3,
        "shown": 3,
        "available": 3,
        "multiple_containers": True,
    }


def test_exact_fixed_window_echo_can_report_rows_without_certifying_coverage():
    args, text = page()
    start, end = "2025-12-31T23:59:58Z", "2026-01-01T00:00:01Z"
    args.update(start_time=start, end_time=end)
    text = _multi(
        text.replace(
            "-60 (UTC) to now (UTC)\n" + STARTED, f"{start} (UTC) to {end} (UTC)"
        )
    )
    assert log_funnel.visible_totals(args, text) == {
        "total": 1200,
        "shown": 1,
        "available": 32,
        "multiple_containers": True,
    }
    assert log_funnel.visible_totals(args, text.replace(end, STAMP)) is None


@pytest.mark.parametrize(
    "marker,anchor",
    [
        (MULTI, "- Log time range:"),
        (MULTI, STARTED),
        (MULTI, "Filtering Applied:"),
        (MULTI, "Display:"),
        (MULTI + "\n" + MULTI, TOTAL),
        (MULTI + "\n- Container: server", TOTAL),
        ("- Container(s): other", TOTAL),
        (" " + MULTI, TOTAL),
        (MULTI + " ", TOTAL),
        (MULTI.lower(), TOTAL),
    ],
)
def test_wrong_position_spelling_and_competing_container_declarations_are_rejected(
    marker, anchor
):
    args, text = page()
    assert anchor in text
    assert (
        log_funnel.visible_totals(args, text.replace(anchor, marker + "\n" + anchor))
        is None
    )


@pytest.mark.parametrize(
    "old,new",
    [
        (POD, "frontend-other"),
        ("- Namespace: boutique", "- Namespace: other"),
        ("-60 (UTC)", "-59 (UTC)"),
        (STAMP, "2026-19-52T00:00:00Z"),
        ("Include filter: '" + INCLUDE, "Include filter: 'other"),
        ("Exclude filter: 'null'", "Exclude filter: 'other'"),
        ("10.0% of total", "10.1% of total"),
        ("Matched: 120", "Matched: 1,20"),
        ("Excluded: 8", "Excluded: 99"),
        ("Remaining: 32", "Remaining: 112"),
        ("31 omitted", "30 omitted"),
        ("Display:", "Display:\nDisplay:"),
        ("Filtering Applied:", "Filtering Applied:\nunsupported regex"),
    ],
)
def test_aggregate_metadata_is_still_bound_to_all_parameters_and_counts(old, new):
    args, text = page()
    assert old in text
    assert log_funnel.visible_totals(args, _multi(text.replace(old, new))) is None


def test_nonempty_rows_must_match_the_display_counter_after_removing_the_separator():
    args, text = page(limit=2)
    shortened = text.split("\n", 1)[1]
    for broken in (
        None,
        "",
        "\n" + shortened,
        "extra\n" + text,
        text + "\n" + text,
        text[: -len(BAR)],
    ):
        assert log_funnel.visible_totals(args, broken) is None
    assert log_funnel.visible_totals(*empty_page()) is None
    assert log_funnel.visible_totals(*page(window=False)) is None
    assert log_funnel.visible_totals(*page(exclude=INCLUDE)) is None


def test_reject_incomplete_unknown_or_inconsistent_scope():
    args, text = page()
    for change in (
        {"limit": True},
        {"limit": 2},
        {"previous": True},
        {"namespace": "other"},
        {"filter": 1},
    ):
        assert log_funnel.visible_totals(args | change, text) is None
    assert (
        log_funnel.visible_totals(
            args | {"pod_name": "unknown"}, text.replace(POD, "unknown")
        )
        is None
    )
    del args["end_time"]
    assert log_funnel.visible_totals(args, text) is None
