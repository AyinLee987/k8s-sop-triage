"""Synthetic UTC log pages for checking two claims about a currency stall."""

import copy
import json
from datetime import datetime

import pytest
from test_log_coverage import PRIVATE, page, record

from triage import currency_timing
from triage.trajectory import review

BASE = datetime.fromisoformat("2027-02-03T03:04:05+00:00")
EPOCH_MS = int(BASE.timestamp()) * 1000
FRONT, ORDER, MONEY = "frontend", "checkoutservice", "currencyservice"
HOME_ID = "ab12cd34-28aa-4f21-95a1-000000000011"
ORDER_ID = "fe77ab89-28aa-4f21-95a1-000000000022"
LIST = "Getting supported currencies..."
CONVERT = "conversion request successful"

HOME_CLAIM = (
    "首页 ab12cd34 03:04:06.107000 开始，currency 的 Getting supported currencies 直到 "
    "03:04:06.320 才出现(+213ms)，请求 03:04:06.3250 完成"
)
ORDER_CLAIM = (
    "currency 日志在 03:04:05.105→03:04:05.315 之间 210ms 完全空白，同期 checkoutservice "
    "PlaceOrder(03:04:05.101)→payment(03:04:05.317) 与 frontend 首页请求都在等待 currency，"
    "恢复后 .315/.316/.320 集中完成"
)


def stamp(ms, nanos=0):
    sec, part = divmod(ms, 1000)
    return f"2027-02-03T03:04:{5 + sec:02d}.{part:03d}{nanos:06d}Z"


def http(ms, message, home=False, elapsed=None):
    event = {
        "timestamp": stamp(ms, 200000 if message in ("placing order", "home") else 0),
        "message": message,
        "severity": "info" if message in ("home", "order placed") else "debug",
        "session": "private-browser" if home else "private-buyer",
        "http.req.id": HOME_ID if home else ORDER_ID,
        "http.req.path": "/" if home else "/cart/checkout",
        "http.req.method": "GET" if home else "POST",
    }
    if elapsed is not None:
        event.update({"http.resp.status": 200, "http.resp.took_ms": elapsed})
    return event


def currency(ms, message=CONVERT):
    return {
        "time": EPOCH_MS + ms,
        "message": message,
        "hostname": "currencyservice-private-pod",
        "name": "currencyservice-server",
        "pid": 19,
        "severity": "info",
    }


def logs():
    return {
        FRONT: [
            http(100, "request started"),
            http(100, "placing order"),
            {**http(319, "order placed"), "order": "private-order"},
            http(325, "request complete", elapsed=225),
            http(1107, "request started", home=True),
            {**http(1107, "home", home=True), "currency": "USD"},
            http(1325, "request complete", home=True, elapsed=218),
        ],
        ORDER: [
            {"timestamp": stamp(ms), "message": message, "severity": "info"}
            for ms, message in (
                (101, '[PlaceOrder] user_id="private-buyer" user_currency="USD"'),
                (317, "payment went through (transaction_id: private-transaction)"),
                (318, 'order confirmation email sent to "private@example.invalid"'),
            )
        ],
        MONEY: [
            currency(105),
            currency(315),
            currency(316),
            currency(320, LIST),
            currency(1108, LIST),
            currency(1110),
            currency(1112),
            currency(1113),
            currency(1319),
        ],
    }


def visible(service, rows):
    return page(
        *map(json.dumps, rows),
        pod_name=f"{service}-private-pod",
        start_time=stamp(0),
        end_time=stamp(2000),
    )


def example(rows=None, *, obj=MONEY, home=HOME_CLAIM, order=ORDER_CLAIM, extra=()):
    pages = [visible(service, events) for service, events in (rows or logs()).items()]
    raw = record([*pages, *extra])
    cause = {
        "object": obj,
        "role": "primary",
        "mechanism": "app",
        "evidence": [home, order],
    }
    report = {"root_causes": [cause], "not_causes": [], "unexplained": []}
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report, ensure_ascii=False)
    return raw


def inspect(raw):
    return currency_timing.inspect(raw, review(raw))


def test_matching_millisecond_suffix_is_not_the_same_event():
    raw = example()
    trace = review(raw)
    before = copy.deepcopy((raw, trace))
    note = currency_timing.inspect(raw, trace)
    assert note["order_to_home_ms"] == 782
    assert note["home_list_ms"] == 1
    assert note["order_gap_ms"] == 210
    assert note["home_gap_ms"] == 206
    text = currency_timing.markdown(note)
    assert text.strip()
    rendered = json.dumps(note, ensure_ascii=False) + text
    for token in (
        HOME_ID[:8],
        ORDER_ID[:8],
        "private",
        PRIVATE,
        "internal-call",
        "example.invalid",
        "2027-02-03",
        "03:04:",
        str(EPOCH_MS)[:10],
    ):
        assert token not in rendered
    assert (raw, trace) == before


@pytest.mark.parametrize(
    ("service", "index", "field", "value"),
    [
        (FRONT, 3, "http.resp.status", 500),
        (FRONT, 6, "http.resp.status", 403),
        (FRONT, 6, "http.resp.took_ms", 17),
        (FRONT, 6, "session", "another-browser"),
        (FRONT, 5, "http.req.id", ORDER_ID),
        (FRONT, 4, "http.req.path", "/cart"),
        (FRONT, 4, "http.req.method", "POST"),
        (FRONT, 3, "container", "sidecar"),
        (
            ORDER,
            0,
            "message",
            '[PlaceOrder] user_id="another-buyer" user_currency="USD"',
        ),
        (ORDER, 1, "timestamp", stamp(1317)),
        (MONEY, 4, "hostname", "currencyservice-other-pod"),
        (MONEY, 4, "name", "unrelated-server"),
        (MONEY, 4, "time", str(EPOCH_MS + 1108)),
        (MONEY, 4, "severity", "error"),
        (MONEY, 4, "pid", True),
        (MONEY, 1, "time", EPOCH_MS + 316),
    ],
)
def test_one_inconsistent_observation_invalidates_the_comparison(service, index, field, value):
    rows = logs()
    rows[service][index][field] = value
    assert inspect(example(rows)) is None


@pytest.mark.parametrize(
    "change",
    [
        {"obj": "checkoutservice"},
        {"home": HOME_CLAIM.replace("ab12cd34", "badbeef0")},
        {"home": HOME_CLAIM.replace("06.107000", "05.107000")},
        {"home": HOME_CLAIM.replace("06.320", "06.108")},
        {"order": ORDER_CLAIM.replace("05.105", "06.105")},
        {"order": ORDER_CLAIM.replace("05.317", "06.317")},
    ],
)
def test_report_must_identify_both_observations(change):
    assert inspect(example(**change)) is None


def test_another_visible_page_supporting_the_claim_blocks_a_counterexample():
    support = visible(MONEY, [currency(1320, LIST)])
    assert inspect(example(extra=[support])) is None


def test_hidden_tool_copy_cannot_replace_a_missing_visible_page():
    raw = example()
    call = raw["tool_calls"][2]
    reply = next(m for m in raw["messages"] if m.get("tool_call_id") == call["tool_call_id"])
    call["result"]["data"] = reply["content"]
    reply["content"] = "unavailable"
    assert inspect(raw) is None


def test_duplicate_completions_can_be_counted_once_but_conflicts_retract_the_note():
    done = logs()[FRONT][-1]
    note = inspect(example(extra=[visible(FRONT, [done])]))
    assert note["checked_homes"] == {"lines": 2, "distinct": 1, "visible_by": 2}
    for change in (
        {"http.req.id": HOME_ID[:8] + "-collision"},
        {"http.resp.took_ms": 200},
        {"session": "conflicting"},
    ):
        assert not inspect(example(extra=[visible(FRONT, [done | change])]))


def test_another_visible_homepage_might_have_overlapped_the_order():
    earlier = http(350, "request complete", True, 180) | {"http.req.id": "other"}
    assert not inspect(example(extra=[visible(FRONT, [earlier])]))
    later = earlier | {"timestamp": stamp(510)}
    note = inspect(example(extra=[visible(FRONT, [later])]))
    assert note["checked_homes"]["distinct"] == 2


def test_a_later_page_with_a_contradictory_completion_retracts_the_order():
    done = logs()[FRONT][3] | {"http.resp.status": 500}
    assert not inspect(example(extra=[visible(FRONT, [done])]))


def test_another_home_spans_the_order_even_without_a_completion_line():
    start = http(50, "request started", True) | {"http.req.id": "another-home"}
    middle = http(400, "home", True) | {"http.req.id": "another-home"}
    assert not inspect(example(extra=[visible(FRONT, [start]), visible(FRONT, [middle])]))


@pytest.mark.parametrize("other_page", [True, False])
def test_dont_choose_the_order_by_whether_it_ended_before_the_homepage(other_page):
    rows = logs()
    second = [line | {"http.req.id": "another-order"} for line in rows[FRONT][:4]]
    second[-1].update({"timestamp": stamp(1150), "http.resp.took_ms": 1050})
    if other_page:
        raw = example(rows, extra=[visible(FRONT, second)])
    else:
        rows[FRONT] = sorted(rows[FRONT] + second, key=lambda line: line["timestamp"])
        raw = example(rows)
    assert not inspect(raw)


def test_only_the_origins_and_claims_in_the_review_are_eligible():
    raw = example()
    assert not currency_timing.inspect(raw, review(example(obj=ORDER)))
    for field in ("call", "turn", "visible_from", "tool", "status", "target", "service"):
        trace = review(raw)
        trace["events"][0][field] = None
        assert not currency_timing.inspect(raw, trace)
    assert not currency_timing.inspect(raw, review(raw) | {"events": []})
    assert not inspect(example(obj="boutique/Pod/currencyservice-other"))
    assert inspect(example(obj="boutique/Pod/currencyservice-private-pod"))


def test_repetition_from_another_frontend_cannot_establish_a_shared_clock():
    done = logs()[FRONT][-1]
    other = page(json.dumps(done), pod_name="frontend-other-pod")
    assert not inspect(example(extra=[other]))


def test_json_escapes_cannot_hide_an_event_supporting_the_citation():
    args, body = visible(MONEY, [currency(1320, LIST)])
    assert not inspect(example(extra=[(args, body.replace("Getting", r"\u0047etting"))]))


def test_an_extra_event_can_disprove_a_supposedly_empty_period():
    assert not inspect(example(extra=[visible(MONEY, [currency(250)])]))
    other = logs()[ORDER][1] | {"timestamp": stamp(301)}
    assert not inspect(example(extra=[visible(ORDER, [other])]))


@pytest.mark.parametrize("start, end", [(-1, -5), (-1, -1), (-2, -1)])
def test_even_without_an_absolute_clock_a_relative_query_must_fit(start, end):
    assert not currency_timing.times_fit({"start_time": start, "end_time": end}, "", 0, 1_000_000_001)
