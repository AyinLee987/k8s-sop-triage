"""Synthetic page counters distinguish text, time and display losses without exporting filters."""

import json
from copy import deepcopy

import pytest
from test_log_handoff_pages import empty, page, record

from triage import log_funnel, log_handoff


def _inspect(raw):
    before = deepcopy(raw)
    report = log_handoff.inspect(raw)
    assert raw == before
    public = json.dumps(report, ensure_ascii=False) + log_handoff.markdown(report)
    for token in ("private", "opaque", "boutique", "frontend-", "tool_call_id", "2026-", "-60"):
        assert token not in public
    return report["rows"]


def _check(row, losses, literal):
    assert row["losses"] == dict(zip(("include", "exclude", "time"), losses, strict=True))
    assert all(type(value) is int and value >= 0 for value in row["losses"].values())
    assert row["total"] == sum(row["losses"].values()) + row["omitted"] + row["shown"]
    assert row["literal_include"] is literal[0]
    assert row["literal_exclude"] is literal[1]


def test_display_limit_does_not_change_any_selection_loss_or_the_visible_totals_contract():
    limited, all_rows = page(limit=1), page(limit=None)
    params, text = page(limit=4)
    mixed = params, text.replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found")
    pages = (limited, all_rows, mixed)
    rows = _inspect(record(*[("success", query) for query in pages]))
    for query, row, shown, multi in zip(pages, rows, (1, 32, 4), (False, False, True), strict=True):
        # 120 matches, 8 exclusions, then 80 lost to time. The formatter's remaining count is 32.
        _check(row, (1080, 8, 80), (False, True))
        assert (row["shown"], row["omitted"]) == (shown, 32 - shown)
        assert row["multiple_containers"] is multi
        assert log_funnel.visible_totals(*query) == {
            "total": 1200,
            "shown": shown,
            "available": 32,
            "multiple_containers": multi,
        }


@pytest.mark.parametrize(
    "query,losses,literal",
    [
        (empty(0, 0, 0), (0, 0, 0), (False, True)),
        (empty(100, 10, 4, multi=True), (90, 4, 6), (False, True)),
        (empty(10, 0, 0, filter="null", exclude_filter=None), (10, 0, 0), (True, False)),
        (empty(11, 3, 3, start_time=None), (8, 3, 0), (False, True)),
    ],
)
def test_empty_pages_account_for_the_last_remaining_rows(query, losses, literal):
    (row,) = _inspect(record(("no_data", query)))
    assert row["state"] == "empty" and row["available"] == 0
    assert row["multiple_containers"] is ("Multiple containers" in query[1])
    _check(row, losses, literal)


def test_json_null_disables_a_filter_while_text_null_can_remove_rows():
    params, body = page(
        total=10, matched=5, available=5, include="null", exclude=None, window=False, limit=None
    )
    include = params, body.replace("private-pattern", "private null")
    exclude = page(total=10, excluded=3, available=7, include=None, window=False, limit=None)
    plain = page(total=3, available=3, include=None, exclude=None, window=False, limit=None)
    a, b, c = _inspect(record(("success", include), ("success", exclude), ("success", plain)))
    _check(a, (5, 0, 0), (True, False))
    _check(b, (0, 3, 0), (False, True))
    _check(c, (0, 0, 0), (False, False))


def test_paired_time_window_reports_counter_losses_without_expanding_visible_totals_scope():
    params, body = page(total=19, available=7, include=None, exclude=None, limit=3)
    params["end_time"] = "-10"
    body = body.replace("to now (UTC)", "to -10 (UTC)")
    assert log_funnel.visible_totals(params, body) is None
    (row,) = _inspect(record(("success", (params, body))))
    _check(row, (0, 0, 12), (False, False))
    assert row["shown"] == 3 and row["omitted"] == 4


def test_malformed_counters_and_tool_errors_cannot_borrow_losses_from_a_good_neighbor():
    params, body = page()
    raw = record(
        ("success", page(excluded=89)),  # 32 available from only 31 surviving matches
        ("no_data", empty(10, 3, 4)),
        ("success", page(window=False)),  # unexplained gap with no time selection
        ("success", (params, body.replace("Remaining: 32", "Remaining: 112"))),
        ("error", page()),
        ("success", page()),
        ("success", page()),
    )
    raw["tool_calls"][-2]["result"]["data"] += "private mutation"
    *untrusted, verified = _inspect(raw)
    assert [row["state"] for row in untrusted] == ["unverified"] * 4 + ["error", "unverified"]
    for row in untrusted:
        assert {"losses", "literal_include", "literal_exclude"}.isdisjoint(row)
    _check(verified, (1080, 8, 80), (False, True))
