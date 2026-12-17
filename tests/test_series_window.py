"""A printed range can identify a checkout request, not a shared payment RPC."""

import json

import pytest
from test_currency_timing import MONEY, currency, example
from test_log_coverage import page
from test_series_coverage import _payment

from scripts import series_coverage as cli
from triage import series_coverage as coverage
from triage import series_window as scope

_DATE = "2027-02-03"
_BEGIN = f"{_DATE}T03:04:00Z"
_END = f"{_DATE}T03:05:00Z"


def _checkout(start=_BEGIN, end=_END):
    return page(
        json.dumps({"timestamp": start, "message": '[PlaceOrder] user_id="private"', "severity": "info"}),
        pod_name="checkoutservice-private-pod",
        start_time=start,
        end_time=end,
        omitted=2,
    )


def _raw(*extra, period="03:04–03:05", start=_BEGIN, end=_END):
    home = period + " 的 5 单，最后一次下游响应→payment 开始处理 为 20/10/30/10/40 ms"
    return example(
        {MONEY: [currency(100)], "paymentservice": [_payment(110), _payment(120)]},
        obj="checkoutservice",
        home=home,
        order="private",
        extra=[_checkout(start, end), *extra],
    )


def _run(raw):
    baseline = coverage.inspect(raw)
    note = coverage.inspect(raw, window=True)
    view = note["series"][0].pop("window")
    assert baseline == note
    return view


@pytest.mark.parametrize("extra,expected", [((), 1), ((_checkout(),), 2)])
def test_same_range_reused_only_on_one_date(extra, expected):
    note = _run(_raw(*extra))
    assert note["span_seconds"] == 60 and note["end_minute"] == "until"
    assert len(note["anchors"]) == expected
    assert note["anchors"][0]["omitted"] == 2 and note["anchors"][0]["visible_from"] == 2
    assert note["payments"][0]["relation"] == "partial"
    assert note["within"] == {"place_order": 1, "paid": 0, "charge": 2, "quote_end": 0, "converted": 1}
    text = "".join(cli._window(note))
    assert not any(k in text + json.dumps(note) for k in ("private", _DATE, "03:04", "03:05"))
    assert "同一时段的支付入口复算" not in text


@pytest.mark.parametrize("period", ["03:05–03:06", "窗口内", "03:04:00–03:05:00", "03:04–03:05:00"])
def test_no_forced_date_or_rounding_of_unmatched_clocks(period):
    assert not _run(_raw(period=period))


def test_same_hour_on_multiple_dates_or_end_interpretations_is_ambiguous():
    assert not _run(_raw(_checkout(_BEGIN.replace("-03T", "-04T"), _END.replace("-03T", "-04T"))))
    assert not _run(_raw(_checkout(end=_END.replace(":05:", ":06:"))))
    note = _run(_raw(end=_END.replace(":05:", ":06:")))
    assert note["end_minute"] == "through" and note["span_seconds"] == 120


def test_last_payment_is_before_start_of_checkout_not_proof_of_no_attempt():
    note = _run(
        _raw(period="03:06–03:07", start=_BEGIN.replace(":04:", ":06:"), end=_END.replace(":05:", ":07:"))
    )
    assert note["within"]["charge"] == 0 and note["within"]["place_order"] == 1
    assert note["last_earlier_entry_ns"] == 114880000000
    assert note["payments"][0]["gap_ns"] == 113000000000
    assert "未见入口不能推断没有发生支付" in "".join(cli._window(note))


def test_exact_right_endpoint_is_not_counted_as_visible_in_both_windows():
    boundary = page(
        json.dumps(
            {
                "timestamp": _END,
                "message": "PaymentService#Charge invoked with request private",
                "severity": "info",
            }
        ),
        pod_name="paymentservice-private-pod",
        start_time=_END,
        end_time=_END.replace(":05:", ":06:"),
    )
    note = _run(_raw(boundary))
    assert note["within"]["charge"] == 2 and note["at_end"] == 1
    assert note["payments"][-1]["relation"] == "boundary"


@pytest.mark.parametrize(
    "window,relation",
    [
        (None, "unknown"),
        ((1, 9), "before"),
        ((1, 10), "boundary"),
        ((1, 11), "partial"),
        ((10, 20), "covers"),
        ((5, 21), "covers"),
        ((19, 25), "partial"),
        ((20, 22), "boundary"),
        ((21, 22), "after"),
    ],
)
def test_touching_ends_are_not_full_overlap(window, relation):
    assert scope._position(window, 10, 20)["relation"] == relation


def test_midnight_can_be_crossed_once_but_not_guessed_from_multiple_days():
    tick = scope._DAY - scope._MINUTE
    period = (tick, scope._MINUTE)
    assert scope._interpret(period, tick, tick + 2 * scope._MINUTE) == "until"
    assert scope._interpret(period, tick, tick + 3 * scope._MINUTE) == "through"
    assert scope._interpret(period, tick, tick + scope._DAY + 2 * scope._MINUTE) is None
