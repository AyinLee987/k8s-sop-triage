"""Offline evidence coverage; raw timing and identifiers must never enter the review packet."""

import json

import pytest
from test_trajectory_review import SECRET, sidecar_record

from triage import cart_scope
from triage.trajectory import review

ENTRY = f"AddItemAsync called with userId={SECRET}, productId={SECRET}, quantity=2"
REPORT = "购物车每次调用（含 AddItem）稳定多出约 200–330ms"


def event(method="GET", path="/cart", ms=204, code=200, identifier=SECRET):
    return json.dumps(
        {
            "http.req.id": identifier,
            "http.req.method": method,
            "http.req.path": path,
            "message": "request complete",
            "timestamp": "2026-09-01T00:00:01.447Z",
            "http.resp.status": code,
            "http.resp.took_ms": ms,
        }
    )


def page(body, service="frontend", label=None, display=None, **params):
    separator = "=" * 80
    pod = service + "-xyz-123"
    count = len(body.splitlines())
    text = "\n".join(
        (
            body,
            separator,
            "LOG QUERY METADATA",
            separator,
            f"- Pod: {label or pod}",
            "- Namespace: boutique",
            "Total logs found before filtering: 9,876",
            display or f"Display: Showing latest {count} of {count + 456:,} filtered logs (456 omitted)",
            separator,
        )
    )
    return "fetch_pod_logs", {"namespace": "boutique", "pod_name": pod, **params}, text


def note(*extra, reason=REPORT, entry=ENTRY, body=None, **kwargs):
    data = sidecar_record(
        page(entry, "cartservice"),
        page(body or event(), **kwargs),
        *extra,
        mechanism="unknown",
        cause=reason,
        alternatives=[],
    )
    trace = review(data)
    result = cart_scope.inspect(data, trace)
    assert SECRET not in json.dumps(trace)
    if result:
        assert SECRET not in json.dumps(result) + cart_scope.markdown(result)
        assert trace == review(data)
    return result


def test_scope_is_local_and_deduplicates_repeated_requests():
    checkout = event("POST", "/cart/checkout", 668, 200, "a")
    reply = note(page(event()), page(checkout + "\n" + event("POST", "/cart/checkout", 321, 500, "b")))
    assert reply["reported_at"] == 5 and reply["claim"] == "root_causes.1"
    assert reply["entries"] == [{"call": 1, "visible_from": 2, "entries": 1}]
    assert reply["pages"] == [
        {
            "call": 2,
            "visible_from": 3,
            "omitted": 456,
            "timings": {"cart": {"n": 1, "min_ms": 204, "max_ms": 204}},
        },
        {
            "call": 4,
            "visible_from": 5,
            "omitted": 456,
            "timings": {"checkout": {"n": 1, "min_ms": 668, "max_ms": 668}},
        },
    ]
    assert "POST /cart 的 302" in cart_scope.markdown(reply)


@pytest.mark.parametrize(
    "reason",
    [
        "购物车路径存在等待",
        "下单 390ms；另有加购请求",
        "AddItem 耗时可能为 300ms",
        "GetCart 慢 300ms，不含 AddItem",
        "尚未验证 AddItem 增加了 300ms 的假设",
    ],
)
def test_do_not_turn_qualifications_into_measured_claims(reason):
    assert note(reason=reason) is None


@pytest.mark.parametrize(
    "extra",
    [
        page(event("POST", "/cart", 437, 302, "add")),
        page(event("POST", "/cart", 170, 500, "add")),
        page(event(ms=13)),
        page(event(), previous=True),
        page(event(), container_name="log-shipper"),
        page(event(), label="frontend-other"),
        page('{"http.req.path":"/cart"'),
        page(event(ms=False)),
        page(event(code=200.0)),
        page(event(identifier="")),
        page(ENTRY + " elapsed=240ms", "cartservice"),
        ("fetch_pod_logs", {"namespace": "boutique", "pod_name": "frontend-a-b"}, event()),
    ],
)
def test_do_not_assert_an_absence_when_scope_or_content_is_uncertain(extra):
    assert note(extra) is None


def test_entry_only_and_bad_counts_are_not_extra_timing_measurements():
    assert note(entry="EmptyCartAsync called") is None
    assert note(body=event(path="/")) is None
    assert note(display="Display: Showing latest 1 of 20 logs (26 omitted)")["pages"][0]["omitted"] is None
    assert note(display="Display: Showing all 1 logs")["pages"][0]["omitted"] is None
