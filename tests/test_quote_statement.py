"""Small direct-call batches against one exact sentence in an otherwise unchanged v4 report."""

from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_cart_rpc_review import example
from test_quote_inquiry import FAILURE, SHIPPING, UN, _replies
from test_visible_failures import CODE

from triage import diagnosis_draft
from triage import quote_statement as statement

A, B, C = "private-zeta", "private-beta", "private-delta"


def _block(claim="continuous", n=2):
    cause = {
        "object": "frontend",
        "role": "primary",
        "mechanism": "unknown",
        "confidence": "medium",
        "cause": "购物车请求失败",
        "explains": "需核对报价调用的返回状态。",
        "evidence": ["前一条", statement.scope(n) + statement.CLAIMS[claim], "后一条"],
        "alternatives": [],
    }
    other = {**cause, "object": "cartservice", "role": "secondary", "evidence": ["保留其他证据"]}
    return {
        "root_causes": [other, cause],
        "not_causes": [{"object": "catalog", "why": "未核实关联"}],
        "unexplained": ["耗时待核实。"],
        "explanation": "保留原解释。",
    }


def _first(*ids):
    rows = [example(FAILURE, key) for key in ids]
    return messages(_page(*(row[0] for row in rows), *(row[1] for row in rows)))


def _row(key, **changes):
    row = _replies((SHIPPING, 1, 1), (UN, UN), UN)["all"]
    return {**row, "request": key, **changes}


def _batch(*rows):
    return tuple(row["request"] for row in rows), {"rows": list(reversed(rows))}


def _check(block, first, batches):
    before = deepcopy((block, first, batches))
    check = statement.inspect(block, first, batches)
    draft = statement.preview(block, first, batches)
    assert (block, first, batches) == before
    assert check is not None and (check.cause, check.evidence) == (1, 1)
    assert check.confirmed + check.refuted + check.unknown == check.total
    if check.state != "counterexample":
        assert draft is check.replacement is None
    else:
        assert check.replacement and draft is not block and diagnosis_draft._v4(draft)
        assert all(key not in check.replacement for key in (A, B, C))
        expected = deepcopy(block)
        evidence = list(expected["root_causes"][1]["evidence"])
        evidence[1] = check.replacement
        expected["root_causes"][1]["evidence"] = evidence
        assert draft == expected and draft != block
        assert statement.preview(draft, first, batches) is None
    return check


def _reject(block, first, batches):
    before = deepcopy((block, first, batches))
    assert statement.inspect(block, first, batches) is None
    assert statement.preview(block, first, batches) is None
    assert (block, first, batches) == before


_SKIP = {"handled": 0, "method_return": None}
_OTHER = {**_SKIP, "registered": "paymentservice", "intercepted": 0, "dispatch_return": None}
_RECOVERED = {"dispatch_return": "OK", "inner_client": "OK"}


@pytest.mark.parametrize(
    ("claim", "changes", "state"),
    [
        ("entered", {"handled": None}, "confirmed"),
        ("entered", {"method_return": None}, "confirmed"),
        ("entered", {"handled": None, "method_return": None}, "unknown"),
        ("entered", _SKIP, "counterexample"),
        ("returned", _RECOVERED, "confirmed"),
        ("returned", {"method_return": "OK"}, "counterexample"),
        ("returned", _OTHER, "counterexample"),
        ("returned", {"method_return": None}, "unknown"),
        ("registered", _SKIP, "confirmed"),
        ("registered", _OTHER, "counterexample"),
        ("registered", {"registered": None}, "unknown"),
        ("continuous", {"handled": None, "intercepted": None}, "confirmed"),
        ("continuous", _OTHER, "counterexample"),
        ("continuous", _RECOVERED, "counterexample"),
        ("continuous", {"dispatch_return": None, "inner_client": "OK"}, "counterexample"),
        ("continuous", {"dispatch_return": None}, "unknown"),
        ("recovery", {"method_return": "OK", "dispatch_return": "OK"}, "confirmed"),
        ("recovery", _RECOVERED, "counterexample"),
        ("recovery", {"method_return": None, "inner_client": "OK"}, "counterexample"),
        ("recovery", {**_SKIP, "inner_client": "OK"}, "counterexample"),
        ("recovery", _SKIP, "unknown"),
        ("recovery", _OTHER, "unknown"),
        ("recovery", {"method_return": None}, "unknown"),
        ("recovery", {"inner_client": None}, "unknown"),
        ("recovery", {"dispatch_return": None, "inner_client": "OK"}, "unknown"),
    ],
)
def test_three_valued_checks_require_specific_measurements(claim, changes, state):
    batches = (_batch(_row(A), _row(B, **changes)),)
    check = _check(_block(claim), _first(A, B), batches)
    assert (check.claim, check.state, check.total) == (claim, state, 2)
    assert (check.confirmed, check.refuted, check.unknown) == {
        "confirmed": (2, 0, 0),
        "unknown": (1, 0, 1),
        "counterexample": (1, 1, 0),
    }[state]


def test_first_source_counterexample_cites_actual_reply_position_across_batches():
    block = _block("recovery", 3)
    # A Python alias in a different field must not turn one edit into two.
    block["unexplained"] = block["root_causes"][1]["evidence"]
    first = _first(A, B, C)
    batches = (_batch(_row(C, inner_client="OK")), _batch(_row(B, **_RECOVERED), _row(A)))
    check = _check(block, first, batches)
    assert (check.confirmed, check.refuted, check.unknown) == (1, 2, 0)
    assert check.replacement == (
        statement.scope(3)
        + "其中第 2、5 行对应补查 #3 第 2 条。"
        + "报价方法返回 Unimplemented。服务端拦截器返回 OK。内层客户端返回 OK。调用方返回 Unimplemented。"
    )


def test_unrequested_targets_remain_unknown_but_a_single_negative_suffices():
    block, first = _block("entered", 3), _first(A, B, C)
    empty = _check(block, first, ())
    assert (empty.state, empty.unknown) == ("unknown", 3)
    partial = _check(block, first, (_batch(_row(B)),))
    assert (partial.state, partial.confirmed, partial.unknown) == ("unknown", 1, 2)
    negative = _check(block, first, (_batch(_row(C, **_OTHER)),))
    assert (negative.state, negative.refuted, negative.unknown) == ("counterexample", 1, 2)
    assert (
        negative.replacement
        == statement.scope(3) + "其中第 3、6 行对应补查 #2 第 1 条。报价方法的进入次数为 0。"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"request": "stale-id"},
        {"request": A},
        {"page": "entry"},
        {"bound": False},
        {"single": False},
        {"tap": 2},
        {"caller": "OK"},
        {"handled": 0},
        {"case": "client"},
    ],
)
def test_bad_receipt_invalidates_even_an_earlier_valid_counterexample(bad):
    first = _batch(_row(A, **_OTHER))
    later = ((B,), {"rows": [_row(B, **bad)]})
    _reject(_block("registered"), _first(A, B), (first, later))


@pytest.mark.parametrize(
    "batches",
    [
        (((A, B), {"rows": [_row(A)]}),),
        (((A,), {"rows": [_row(A), _row(B)]}),),
        (((A, B), {"rows": [_row(B), _row(B)]}),),
        (_batch(_row(A)), _batch(_row(A))),
        (_batch(_row(A), _row(A)),),
        (_batch(_row("stale-id")),),
        (_batch(),),
        (([A], {"rows": [_row(A)]}),),
        (((A,), {"rows": [_row(A)], "source": "other"}),),
        [_batch(_row(A))],
    ],
)
def test_malformed_batches_cannot_shrink_the_denominator_or_shift_citations(batches):
    _reject(_block(), _first(A, B), batches)


def test_receipt_for_old_prefix_or_non_quote_target_is_not_reusable():
    old = (_batch(_row(A), _row(B, **_OTHER)),)
    _reject(_block(), _first(A, C), old)
    for reason in (CART.replace("Unavailable", UN), CONVERT.replace("Unavailable", UN), QUOTE):
        prefix = messages(_page(*example(FAILURE, A), *example(reason, B), *example(FAILURE, C)))
        _reject(_block(), prefix, old)
        _reject(_block(n=3), prefix, (_batch(_row(A), _row(B), _row(C)),))
        valid = (_batch(_row(A), _row(C, method_return="OK")),)
        check = _check(_block("returned"), prefix, valid)
        assert check.total == 2
        assert check.replacement == statement.scope(2) + "其中第 5、6 行对应补查 #2 第 1 条。报价方法返回 OK。"


def test_counterexample_never_fills_an_absent_checkpoint():
    batches = (_batch(_row(B, method_return=None, inner_client="OK")),)
    check = _check(_block("recovery"), _first(A, B), batches)
    assert (check.refuted, check.unknown) == (1, 1)
    assert check.replacement == (
        statement.scope(2)
        + "其中第 2、4 行对应补查 #2 第 1 条。"
        + "服务端拦截器返回 Unimplemented。内层客户端返回 OK。调用方返回 Unimplemented。"
    )


def test_repeated_rows_do_not_inflate_n_and_only_a_single_frontend_exchange_is_in_scope():
    a, b = example(FAILURE, A), example(FAILURE, B)
    batches = (_batch(_row(A), _row(B, **_OTHER)),)
    repeated = messages(_page(*a, *a, *b, omitted=19))
    check = _check(_block("registered"), repeated, batches)
    assert check.total == 2
    assert (
        check.replacement
        == statement.scope(2) + "其中第 5、6 行对应补查 #2 第 1 条。该接收端只注册了 paymentservice。"
    )
    _reject(_block(n=3), repeated, batches)
    _reject(_block(n=1), _first(A), (_batch(_row(A)),))
    _reject(_block(), messages(_page(*a), _page(*b)), batches)
    _reject(_block(), messages(_page(*a, *b, {**b[1], CODE: 200})), batches)
    failed = _first(A, B)
    failed[1]["status"] = "error"
    _reject(_block(), failed, batches)


def test_only_one_whole_frontend_evidence_item_in_a_valid_v4_block():
    first, batches = _first(A, B), (_batch(_row(A), _row(B, **_OTHER)),)
    for change in ("duplicate", "other", "object", "text", "not_list", "missing", "wrong_query", "extra"):
        block = _block()
        other, cause = block["root_causes"]
        sentence = cause["evidence"][1]
        if change == "duplicate":
            cause["evidence"].append(sentence)
        elif change == "other":
            other["evidence"].append(statement.scope(2) + statement.CLAIMS["registered"])
        elif change == "object":
            cause["object"] = "shippingservice"
        elif change == "text":
            cause["evidence"][1] = "假如" + sentence
        elif change == "not_list":
            cause["evidence"] = sentence
        elif change == "missing":
            del cause["confidence"]
        elif change == "wrong_query":
            cause["evidence"][1] = sentence.replace("#1", "#2")
        else:
            block["answer"] = "do not rewrite"
        _reject(block, first, batches)
