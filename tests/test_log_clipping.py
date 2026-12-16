"""The post-format warning can replace one row while preserving every footer counter."""

import json

import pytest
import test_cart_scope as cart
import test_log_window as windows
from test_log_coverage import inspect, page, record
from test_log_funnel import page as formatted

from triage import log_control, log_funnel, log_preview, trajectory

MARK = "[... PREVIOUS LOGS ABOVE THIS LINE HAVE BEEN TRUNCATED]"


@pytest.mark.parametrize("limit", [1, 2, None])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_clipping_notice_can_exactly_replace_a_row(limit, newline):
    params, text = formatted(
        total=2, matched=2, excluded=0, available=2, limit=limit, include=None, exclude=None
    )
    clipped = (MARK + "\n" + text.partition("\n")[2]).replace("\n", newline)
    assert len(clipped.splitlines()) == len(text.splitlines())
    assert log_funnel.visible_totals(params, text)
    assert log_control.usable(params, text)
    assert not log_funnel.visible_totals(params, clipped)
    assert not log_control.usable(params, clipped)
    assert trajectory._display_coverage(clipped, clipped, params) is False
    assert trajectory._display_coverage(text, text, params) is (limit != 1)


def test_do_not_infer_complete_coverage_from_a_warning_without_a_footer():
    clipped = "\n" + MARK + "\n- Namespace: boutique"
    assert not log_control.usable({}, clipped)
    wrapped = 'tool_call_metadata={"tool_name":"fetch_pod_logs"}\n' + clipped
    assert trajectory._display_coverage(wrapped, None, {}) is False
    assert trajectory._display_coverage("healthy", None, {}) is None
    assert not log_control.usable({}, MARK + "partial")


def test_warning_changes_the_validity_of_the_counts_not_the_payload():
    original = record([page(MARK, "line", omitted=13)])
    saved = json.dumps(original)
    assert not inspect(original)
    assert saved == json.dumps(original)
    assert inspect(record([page(json.dumps({"message": MARK}), "line", omitted=13)]))
    assert not log_preview.clipped("quoted " + MARK)
    assert not log_preview.clipped("line\n" + MARK)


def test_clipped_body_does_not_become_a_wide_window_control():
    wide = windows.query(windows.LEFT, windows.RIGHT, [MARK, windows.LINE])
    report = windows.audit(windows.trace([windows.query()], [wide]))
    assert [r["code"] for r in report["findings"]] == ["same_second_empty"]


def test_do_not_count_truncated_pages_as_complete_cart_samples():
    assert cart.note()
    assert not cart.note(body=MARK + "\n" + cart.event())
    assert not cart.note(entry=MARK + "\n" + cart.ENTRY)
