"""Only a scoped time range, a compatible page and a weak exclusion earn a question."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD, STAMP, page
from test_series_followup import _history

from triage import checkout_exclusions as check
from triage import payment_review, trajectory

_NOTE = "checkoutservice 内部 [PlaceOrder] → [payment] 耗时 183–868ms，尚未解释"
_POD = "checkoutservice-private-abcdef"
_GROUP = "boutique/deployment/productcatalogservice, currencyservice、shippingservice, emailservice"
_WHY = "CPU 低，日志无异常"


def reply(objects=_GROUP, why=_WHY, gap=_NOTE, *, extra=(), roots=(), gaps=()):
    report = {
        "root_causes": [{"object": name} for name in roots],
        "not_causes": [{"object": objects, "why": why}, *extra],
        "unexplained": [gap, *gaps],
    }
    return {"role": "assistant", "content": json.dumps(report)}


def log(*, order=(0, 1, 2, 0, 1, 2), times=(0, 183, 211, 900, 1768, 1800), relative=True, omitted=0):
    n = len(order)
    args, example = page(
        total=n + omitted,
        matched=n + omitted,
        excluded=0,
        available=n + omitted,
        limit=n,
        include="PlaceOrder|payment|confirmation",
        exclude=None,
    )
    args["pod_name"] = _POD
    footer = example.split("\n", n)[-1].replace(POD, _POD).replace(STAMP, "2026-01-01T00:01:00Z")
    if not relative:
        args.update(start_time=STAMP, end_time="2026-01-01T00:00:42Z")
        footer = footer.replace(
            "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
            f"{STAMP} (UTC) to 2026-01-01T00:00:42Z (UTC)",
        )
    rows = []
    for kind, t in zip(order, times, strict=True):
        message = payment_review._ORDER[kind] + "private-123" if kind is not None else "unrelated"
        stamp = f"2026-01-01T00:00:{t // 1000:02d}.{t % 1000:03d}Z"
        rows.append(json.dumps({"timestamp": stamp, "severity": "info", "message": message}))
    return args, "\n".join([*rows, footer])


@pytest.mark.parametrize("relative", [True, False])
@pytest.mark.parametrize("omitted", [0, 3])
def test_grouped_reason_keeps_one_field_and_only_preparation_dependencies(relative, omitted):
    h = _history(log(relative=relative, omitted=omitted))
    pending = reply(extra=[{"object": "cartservice", "why": "日志无报错，但仍无法排除"}])
    before = deepcopy((h, pending))
    note = check.review(h, pending)
    assert note["state"] == "check_only" and note["turn"] == 2
    assert note["field"] == "unexplained.0" and note["range_ms"] == [183, 868]
    assert note["questions"] == [
        {"field": "not_causes.0.why", "objects": 4, "review": list(trajectory.PRE_PAYMENT[1:])}
    ]
    assert note["source"] == {
        "issued": 1,
        "returned": 1,
        "turn": 1,
        "visible_from": 2,
        "shown": 6,
        "omitted": omitted,
        "relative": relative,
        "filtered": True,
        "possible": 1,
        "compatible": 1,
        "pairs": 2,
    }
    text = check.describe(note)
    assert "支付通过" in text and "Charge" in text and "不能确认" in text and "筛选" in text
    assert all(
        secret not in repr(note) + text
        for secret in (_POD, "private-123", "emailservice", "2026-", "PlaceOrder|", "cartservice")
    )
    assert before == (h, pending)


@pytest.mark.parametrize("service", trajectory.PRE_PAYMENT)
def test_single_explicit_dependencies(service):
    h = _history(log())
    assert check.review(h, reply(service))["questions"][0]["review"] == [service]
    assert check.review(h, reply(service, roots=[service])) is None
    assert check.review(h, reply(service, extra=[{"object": service, "why": "unknown"}])) is None


@pytest.mark.parametrize(
    "obj",
    [
        "other/deployment/productcatalogservice",
        "checkoutservice",
        "paymentservice",
        "emailservice",
        "cartservice or shippingservice",
        "cartservice、cartservice",
        "cartservice-x",
        "cartservice（对照）",
        "不含 cartservice",
    ],
)
def test_do_not_admit_similar_or_ambiguous_objects(obj):
    assert not check.review(_history(log()), reply(obj))


@pytest.mark.parametrize(
    "why",
    [
        "日志无异常，但同一请求已有客户端计时",
        "未见报错，已查证追踪",
        "日志没有异常，无法排除",
        "日志无异常，仍需复查",
        "日志无错误，不代表无延迟",
        "日志没有异常，p50 正常",
        "日志无异常，服务端耗时 2ms",
        "CPU 正常",
        "日志显示至少一个错误",
        "未核实",
        "没有日志",
        "引用日志无异常，但不应排除",
    ],
)
def test_do_not_flatten_qualified_or_independent_evidence(why):
    assert check.review(_history(log()), reply(why=why)) is None


@pytest.mark.parametrize(
    "gap",
    [
        _NOTE + "，已解释",
        _NOTE + "，已经解释清楚",
        _NOTE + "，实际由支付服务解释",
        _NOTE + "，可能是网络",
        _NOTE + "，这段在报价结束之后",
        _NOTE + "，只讨论末次换汇",
        _NOTE.replace("payment", "Charge"),
        _NOTE.replace("耗时", "后耗时"),
        _NOTE.replace("183", "185"),
        _NOTE.replace("183", "0"),
        _NOTE.replace("183", "901"),
        _NOTE.replace("868ms", "868秒"),
        _NOTE.replace("checkoutservice", "frontend"),
        _NOTE.replace("内部", "支付入口"),
        _NOTE + "，另有 20-40ms",
        _NOTE + "，更正",
        _NOTE + "，假如如此",
    ],
)
def test_no_warning_for_other_durations_boundaries_or_resolved_intervals(gap):
    assert check.review(_history(log()), reply(gap=gap)) is None


def test_interleaving_keeps_both_possible_assignments():
    h = _history(log(order=(0, 0, 1, 1), times=(0, 20, 203, 868)))
    # Starts at 0 and 20. Interchanging the two ends gives 183..868
    # or 203..848. Neither time comparison proves the order identifier.
    for span in ("183–868", "203–848"):
        note = check.review(h, reply(gap=_NOTE.replace("183–868", span)))
        assert note["source"]["possible"] == 2 and note["source"]["compatible"] == 1
    assert check.review(h, reply(gap=_NOTE.replace("183–868", "203–868"))) is None


@pytest.mark.parametrize(
    "shape,times",
    [
        ((0, 1, 1, 0), (0, 183, 900, 1768)),
        ((0, 1, 2, 0, 1), (0, 183, 211, 900, 1768)),
        ((0, 1, None, 0, 1), (0, 183, 211, 900, 1768)),
        ((0, 1, 0, 1), (0, 183, 183, 1051)),
        ((0, 1, 0, 1), (0, 183, 180, 1048)),
        ((0, 1, 0, 1), (0, 183, 59132, 60000)),
        ((0, 1, 0, 1), (0, 183, 59133, 60001)),
        ((0,) * 6 + (1,) * 6, tuple(range(12))),
    ],
)
def test_no_incomplete_ambiguous_clock_or_over_limit_page(shape, times):
    assert check.review(_history(log(order=shape, times=times)), reply()) is None


@pytest.mark.parametrize(
    "bad",
    [
        "pod",
        "metadata",
        "clock",
        "query",
        "approval",
        "pending",
        "mixed",
        "multiple",
        "withdrawn",
        "repeated",
        "receipt",
        "refusal",
    ],
)
def test_invalid_boundary_and_identity_are_withheld(bad):
    h = _history(log())
    pending = reply()
    msg = h[-1]
    for key, before, after in [
        ("pod", '"severity":', '"pod":"other","severity":'),
        ("metadata", "- Namespace: boutique", "- Namespace: other"),
        ("clock", "Query executed at:", "Other:"),
        ("query", "-60 (UTC)", "-90 (UTC)"),
    ]:
        if bad == key:
            assert before in msg["content"]
            msg["content"] = msg["content"].replace(before, after)
    if bad == "approval":
        msg["pending_approval"] = True
    if bad == "pending":
        h = h[:-1]
    if bad == "mixed":
        h = _history(log(), log())
        h.insert(3, {"role": "user", "content": "next case"})
    if bad == "multiple":
        h = _history(log(), log())
    if bad == "withdrawn":
        pending["tool_calls"] = [{}]
    if bad == "repeated":
        pending = reply(gaps=[_NOTE])
    if bad == "receipt":
        msg["status"] = "error"
    if bad == "refusal":
        pending["provider_specific_fields"] = {"refusal": "declined"}
    assert check.review(h, pending) is None
    assert check.describe(None) == ""


_PAID = "checkoutservice 内部 prepare 阶段（[PlaceOrder] → payment went through）耗时 183–868ms，未解释"


def test_success_endpoint_checks_all_direct_methods_and_keeps_one_group():
    h = _history(log())
    pending = reply(_GROUP + ", paymentservice, cartservice, adservice, redis-cart", gap=_PAID)
    before = deepcopy((h, pending))
    public = check.public(check.review(h, pending))
    assert public["questions"] == [
        {
            "field": "not_causes.0.why",
            "objects": 8,
            "methods": ["GetCart", "GetProduct", "Convert", "GetQuote", "Charge"],
        }
    ]
    assert "GetQuote、Charge" in check.describe(public)
    assert "paymentservice" not in str(public)
    assert "paymentservice" not in trajectory.PRE_PAYMENT
    assert (h, pending) == before


def test_payment_only_requires_weak_unique_exclusion_and_scoped_timing():
    h = _history(log())
    svc = "paymentservice"
    draft = reply(svc, gap="checkoutservice PlaceOrder -> payment went through 等待 183-868ms")
    note = check.review(h, draft)
    assert check.public(note)["questions"][0]["methods"] == ["Charge"]
    assert not check.review(h, reply(svc, gap=_PAID, roots=[svc]))
    assert not check.review(h, reply(svc, gap=_PAID, extra=[{"object": svc, "why": "日志无错误"}]))
    assert not check.review(h, reply(svc, gap=_PAID, gaps=[_NOTE]))
    assert not check.review(h, reply(svc, gap=_PAID.replace("183", "187")))
    for why in ["日志无错误，只排除报错", "日志无异常，逐笔计时正常", "日志无异常，发起时刻已核对"]:
        assert not check.review(h, reply(svc, gap=_PAID, why=why))
    report = json.loads(draft["content"])
    report["not_causes"][0]["evidence"] = ["逐笔时间已查"]
    assert not check.review(h, dict(draft, content=json.dumps(report)))


@pytest.mark.parametrize(
    "text",
    [
        _NOTE,
        _PAID.replace("payment went through", "payment"),
        _PAID.replace("payment went through", "payment started"),
        _PAID.replace("payment went through", "payment（另见 payment went through）"),
        _PAID.replace("[PlaceOrder]", "NotPlaceOrder"),
        _PAID.replace("through", "throughX"),
        _PAID.replace("through", "through 前"),
        _PAID.replace("through", "through → receipt"),
        _PAID.replace("through", "through 未发生"),
    ],
)
def test_payment_name_alone_does_not_expand_the_review(text):
    assert not check.review(_history(log()), reply("paymentservice", gap=text))
