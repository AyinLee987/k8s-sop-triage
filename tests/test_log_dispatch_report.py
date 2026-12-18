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


def _candidate():
    return {
        "source": "pilots",
        "trace": 1,
        "turn": 4,
        "issued": 9,
        "position": 2,
        "batch": 3,
        "choice": "lookback_filter",
        "state": "ready",
        "field": "exclude_filter",
        "arguments": _PRIVATE,
    }


def _optional():
    record = _record()
    record.update(static_reason="invalid_json", static_action="verify")
    return record


@pytest.mark.parametrize(
    "field,description",
    [("filter", "给包含条件补引号"), ("exclude_filter", "给排除条件补引号")],
)
def test_one_position_preview_does_not_authorize_an_ordinary_draft(field, description):
    data = _report()
    data["failed_calls"] = [_optional()]
    data["all"]["static"]["matching_previews"] = 0
    inputs = (data, [{**_candidate(), "field": field}])
    before = deepcopy(inputs)
    html = page.render(*inputs)
    assert inputs == before and _PRIVATE not in html
    assert f"同批第 2/3 项 · {description}" in html
    assert '"action": "需核对", "option":' in html
    assert '"action": "有草稿"' not in html
    (entry,) = page._entries(data["failed_calls"], inputs[1])
    assert "option" not in entry["default"]


def test_use_issued_order_for_mixed_batch_and_leave_held_items_alone():
    first = {**_optional(), "issued": 8, "returned": 9}
    second = {**_optional(), "issue": "time", "static_reason": "literal_end_time"}
    options = [
        {**_candidate(), "choice": "open_end"},
        {**_candidate(), "issued": 8, "position": 1, "state": "held"},
    ]
    held, ready = page._entries([first, second], options)
    assert "option" not in held["static"]
    assert ready["static"]["option"] == "同批第 2/3 项 · 确认按最近一段时间查询"


@pytest.mark.parametrize(
    "change",
    [
        {"state": "sent"},
        {"source": "learning_and_incident"},
        {"trace": True},
        {"trace": 2},
        {"issued": 8},
        {"turn": 3},
        {"position": False},
        {"position": 0},
        {"position": 4},
        {"position": 10, "batch": 10},
        {"batch": True},
        {"batch": -1},
        {"choice": "open_end"},
        {"field": _PRIVATE},
    ],
)
def test_reject_unbound_or_unsafe_options(change):
    with pytest.raises((KeyError, ValueError)):
        page._entries([_optional()], [{**_candidate(), **change}])


@pytest.mark.parametrize(
    "records,options",
    [
        ([_optional()], []),
        ([], [_candidate()]),
        ([_optional()], [_candidate()] * 2),
        ([_optional()] * 2, [_candidate()]),
        ([_record()], [_candidate()]),
        ([{**_optional(), "static": "other"}], [_candidate()]),
        ([{**_optional(), "static_action": "preview"}], [_candidate()]),
        ([{**_optional(), "issue": "time"}], [_candidate()]),
    ],
)
def test_reconcile_full_candidate_set(records, options):
    with pytest.raises((KeyError, ValueError)):
        page._entries(records, options)


def test_pair_and_filter_details_do_not_change_direct_draft_counts():
    paired = {**_candidate(), "state": "held", "pair": "exclude_filter"}
    (item,) = page._entries([_optional()], [paired])
    assert item["static"]["action"] == "需核对" and "option" not in item["static"]
    assert "同批第 2/3 项" in item["static"]["pair"]
    assert "给排除条件补引号" in item["static"]["pair"]
    assert "pair" not in item["default"]
    clock = {**_optional(), "issue": "time", "static_reason": "literal_end_time"}
    option = {
        **_candidate(),
        "state": "held",
        "choice": "open_end",
        "literal": ["filter"],
    }
    (item,) = page._entries([clock], [option])
    assert "只保留" in item["static"]["risk"]
    assert "risk" not in item["default"] and _PRIVATE not in str(item)
    with pytest.raises(KeyError):
        page._entries([clock], [{**option, "literal": [_PRIVATE]}])


@pytest.mark.parametrize(
    "changes",
    [
        {"pair": "filter"},
        {"pair": _PRIVATE, "state": "held"},
        {"literal": ["exclude_filter"], "state": "held"},
        {"pair": "exclude_filter", "literal": ["exclude_filter"], "state": "held"},
    ],
)
def test_extra_selection_requires_a_compatible_held_position(changes):
    with pytest.raises((KeyError, ValueError)):
        page._entries([_optional()], [{**_candidate(), **changes}])
