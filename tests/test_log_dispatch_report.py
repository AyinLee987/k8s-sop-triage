"""Ensure only checked coordinates and closed labels are embedded in the local replay."""

from copy import deepcopy

import log_dispatch_report as page
import pytest

_PRIVATE = "</script><script>alert('private')</script>"


def _record():
    return {
        "source": "pilots",
        "trace": 1,
        "issue": "invalid_arguments",
        "turn": 4,
        "issued": 9,
        "returned": 8,
        "default": "none",
        "static": "match",
        "static_reason": "unquoted",
        "static_prior": [3],
        "static_action": "preview",
        "context": _PRIVATE,
    }


def _report():
    return {
        "failed_calls": [_record()],
        "all": {
            "failures": 1,
            "logs": 5,
            "outcomes": {"success": 3, "no_data": 1},
            "default": {"matching": 0, "matching_previews": 0},
            "static": {
                "matching": 1,
                "matching_previews": 1,
                "on_success": 0,
                "on_no_data": 0,
            },
            "traces_with_failures": 1,
            "evidence": {"strict": 5, "specialized": 0, "duplicate_copy": 0},
        },
        "per_source": {
            "pilots": {"traces": 38},
            "learning_and_incident": {"traces": 25},
        },
    }


def test_renderer_contains_only_closed_labels_and_independent_coordinates():
    report = _report()
    baseline = deepcopy(report)
    html = page.render(report)
    assert report == baseline and _PRIVATE not in html and "{{" not in html
    assert "/*ROWS*/" not in html and "default-src " in html and "有草稿" in html
    assert '"issued": 9, "returned": 8' in html
    assert "参数值缺引号 · 依据 #3" in html and "试跑 01" in html
    assert (
        page._entry({**_record(), "source": "learning_and_incident", "trace": 25})[
            "trace"
        ]
        == "单次告警"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"source": _PRIVATE},
        {"trace": True},
        {"issued": 0},
        {"returned": -1},
        {"turn": 1.2},
        {"static_prior": [9]},
        {"static_prior": [_PRIVATE]},
        {"static_action": _PRIVATE},
        {"static_reason": _PRIVATE},
        {"static": _PRIVATE},
        {"issue": _PRIVATE},
    ],
)
def test_unknown_labels_and_future_coordinates_cannot_be_rendered(change):
    with pytest.raises((ValueError, KeyError)):
        page._entry({**_record(), **change})


@pytest.mark.parametrize("change", ["failures", "matching", "matching_previews"])
def test_reject_inconsistent_totals(change):
    payload = _report()
    target = payload["all"] if change == "failures" else payload["all"]["static"]
    target[change] = 12
    with pytest.raises(ValueError):
        page.render(payload)


def test_after_reply_is_a_separate_checked_observation():
    data = {
        **_record(),
        "issue": "oversized",
        "after_reply": {"visible_from": 7, "cap": 25000, "data": _PRIVATE},
    }
    receipt = page._entry(data)["after"]
    assert "第 7 轮" in receipt and "25,000" in receipt and _PRIVATE not in receipt
    for change in (
        {"visible_from": 4},
        {"visible_from": True},
        {"cap": 0},
        {"cap": _PRIVATE},
        {"cap": 10**9},
    ):
        with pytest.raises(ValueError):
            page._entry({**data, "after_reply": {**data["after_reply"], **change}})
    with pytest.raises(ValueError):
        page._entry({**data, "issue": "invalid_arguments"})
