"""The write-duration check never infers a missing request from an invalid page."""

import json
from copy import deepcopy

import pytest
from test_cart_scope import ENTRY, REPORT, event
from test_currency_probe import exchange, pending
from test_log_stages import page as empty_page
from test_series_followup import _page

from triage import cart_write_timing as check

_CART = "cartservice-abcdef123-x12yz"
_FRONT = "frontend-abcdef123-x12yz"
_TOOL = "fetch_pod_logs"
_GET = json.loads(event(identifier="hidden-request"))
_POST = json.loads(event(method="POST", path="/cart", identifier="hidden-write", code=302))
_ORDER = json.loads(event(method="POST", path="/cart/checkout", identifier="hidden-order", ms=660))


def _page_for(pod, *rows, omitted=0):
    return _page(
        *rows,
        pod_name=pod,
        limit=len(rows),
        filter=None,
        exclude_filter=None,
        start_time="2026-09-01T00:00:00Z",
        end_time="2026-09-01T00:01:00Z",
        omitted=omitted,
    )


def entry(cid="cart", line=ENTRY, pod=_CART):
    args, body = _page_for(pod, {})
    return exchange(_TOOL, cid, args, body.replace("{}", line, 1))


def front(*rows, cid="front", pod=_FRONT, omitted=0):
    args, body = _page_for(pod, *(rows or [_GET]), omitted=omitted)
    return exchange(_TOOL, cid, args, body)


def empty(cid="blank", **changes):
    args, body = empty_page(matched=0, pod_name=_FRONT, **changes)
    return exchange(_TOOL, cid, args, body)


def decision(*, obj="boutique/pod/" + _CART, cause=REPORT, role="primary"):
    return pending(object=obj, cause=cause, role=role, evidence=["hidden-claim"])


def test_ask_about_a_claim_not_about_repeated_entry_lines():
    history = [*entry(), *front(_GET, _ORDER, omitted=5), *empty(), *entry("again"), *front(cid="duplicate")]
    draft = decision()
    before = deepcopy([history, draft])
    view = check.review(history, draft)
    assert view["turn"] == 6 and view["field"] == "root_causes.0.cause" and view["form"] == "group"
    assert [p["lines"] for p in view["entries"]] == [[1], [1]]
    assert len(view["pages"]) == 1 and view["pages"][0]["omitted"] == 5
    assert view["pages"][0]["timings"] == {
        "cart": {"n": 1, "min_ms": 204, "max_ms": 204},
        "checkout": {"n": 1, "min_ms": 660, "max_ms": 660},
    }
    assert view["pages"][0]["lines"] == [1, 2]
    assert view["empty_frontend"][0]["issued"] == 3
    assert all(
        s not in str(view) for s in ("hidden", "private", "AddItem", "2026-", _CART, _FRONT, ENTRY, REPORT)
    )
    assert before == [history, draft]


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("status", [200, 302, 400, 500, None])
@pytest.mark.parametrize("path", ["/cart", "/cart/", "/cart?item=x"])
def test_even_a_failed_or_unmeasured_write_completion_cancels_this_check(first, status, path):
    row = {**_POST, "http.req.path": path, "http.resp.status": status}
    if status is None:
        row.pop("http.resp.took_ms")
    witness = front(row, cid="other")
    good = [*entry(), *front()]
    h = witness + good if first else good + witness
    assert check.review(good, decision())
    assert not check.review(h, decision())


@pytest.mark.parametrize(
    "change",
    [
        {"cause": "GetCart 比 AddItem 慢 300ms"},
        {"cause": "有加购入口，无法确定耗时"},
        {"cause": "加购已发生，GetCart 耗时 300ms"},
        {"role": "secondary"},
        {"obj": "boutique/pod/" + _CART + "x"},
        {"obj": "boutique/pod/" + _CART[:-1] + "a"},
        {"obj": "other/pod/" + _CART},
        {"obj": "checkoutservice"},
        {"obj": "cartservice / frontend"},
    ],
)
def test_prompt_requires_a_direct_primary_write_premise(change):
    assert not check.review([*entry(), *front()], decision(**change))


@pytest.mark.parametrize(
    "extra",
    [
        front(_GET, _GET, cid="repeat"),
        front({**_GET, "http.resp.took_ms": False}, cid="conflict"),
        front({**_GET, "http.resp.took_ms": 203}, cid="other"),
        front({**_GET, "namespace": "other"}, cid="outside"),
        front({**_GET, "hostname": "other"}, cid="wrong"),
        front({**_GET, "container": "sidecar"}, cid="foreign"),
        front(cid="new-front", pod=_FRONT[:-1] + "a"),
        entry("new-cart", pod=_CART[:-1] + "a"),
        entry("unknown", "AddItemAsync called with incomplete payload"),
        empty(multi=True),
    ],
)
def test_ambiguous_or_conflicting_page_vetoes_an_earlier_match(extra):
    assert not check.review([*entry(), *front(), *extra], decision())


@pytest.mark.parametrize(
    "bad",
    [
        "names",
        "echo",
        "extra",
        "error",
        "unsigned",
        "duplicate",
        "mixed",
        "pending",
        "partial",
        "no_cart",
        "no_front",
    ],
)
def test_incomplete_histories_have_no_advice(bad):
    h, d = [*entry(), *front()], decision()
    if bad == "names":
        h[1]["name"] = "different"
    if bad == "echo":
        h[3]["content"] = h[3]["content"].replace(_FRONT, "other", 1)
    if bad == "extra":
        h[3]["data"] = "hidden-request"
    if bad == "error":
        h[3]["status"] = "error"
    if bad == "unsigned":
        d["provider_specific_fields"] = {"refusal": "hidden"}
    if bad == "duplicate":
        h.extend(front())
    if bad == "mixed":
        h.insert(2, {"role": "user", "content": "next"})
    if bad == "pending":
        h[1]["pending_approval"] = True
    if bad == "partial":
        h = h[:-1]
    if bad == "no_cart":
        h = h[2:]
    if bad == "no_front":
        h = h[:2] + empty()
    assert not check.review(h, d)


def test_log_reply_numbers_follow_actual_order():
    c, f = entry(), front()
    multi = {"role": "assistant", "tool_calls": [c[0]["tool_calls"][0], f[0]["tool_calls"][0]]}
    note = check.review([multi, f[1], c[1]], decision())
    assert note["turn"] == 2 and note["entries"][0]["returned"] == 2 and note["pages"][0]["returned"] == 1
    assert not check.review([multi, f[1]], decision())


def test_duplicate_completion_with_changed_session_blocks_timing_summary():
    a = front({**_GET, "session": "a"})
    b = front({**_GET, "session": "b"}, cid="clash")
    assert check.review([*entry(), *a], decision())
    assert not check.review([*entry(), *a, *b], decision())


def test_literal_null_clock_on_cart_never_becomes_a_log_page():
    h = [*entry(), *front()]
    args, _ = _page_for(_CART, {})
    args.update(start_time="-60", end_time="null")
    extra = exchange(_TOOL, "bad-clock", args, "Cannot parse 'null'")
    view = check.review([*h, *extra], decision())
    assert view["unsupported_cart"] == 1 and not view["empty_frontend"]
    assert not check.review([*front(), *extra], decision())
    assert not check.review([*h, *exchange(_TOOL, "conflict", args, "null " + ENTRY)], decision())
    args["pod_name"] = _FRONT
    assert not check.review([*h, *exchange(_TOOL, "bad-clock", args, "Cannot parse 'null'")], decision())


def test_empty_result_with_conflicting_status_is_not_a_verified_page():
    extra = empty()
    extra[1].update(status="success")
    assert not check.review([*entry(), *front(), *extra], decision())
