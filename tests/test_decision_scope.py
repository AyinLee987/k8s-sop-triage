"""Only visible checkout errors or an isolated cart burst can support a scope question."""

import json
from copy import deepcopy

import pytest
from test_cart_burst import _group
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_symptom_scope import fixture
from test_visible_failures import CODE, METHOD, PATH, REQ, STAMP, pair

from triage import decision_scope as review

_CARD = "rpc error: code = Code(400) desc = cannot process visa_electron credit cards. Only VISA or MasterCard is accepted."


def _card(key="private-req"):
    e, d = pair(key, **{METHOD: "POST", PATH: "/cart/checkout"})
    return {**e, METHOD: "POST", PATH: "/cart/checkout", "error": _CARD}, d


def _scenario(card, *pages):
    record, _, _ = fixture(card)
    report = json.loads(record["result"])
    report["root_causes"][0]["object"] = "frontend"
    report["root_causes"][1]["object"] = "paymentservice" if card else "shippingservice"
    default = _card() if card else _group(3, 3, 4, 5)
    history = record["messages"] + messages(*(pages or (_page(*default, omitted=3),)))
    return history, report


def _check(history, report, **fields):
    pending = {"role": "assistant", "content": json.dumps(report, ensure_ascii=False), **fields}
    original = deepcopy((history, pending))
    result = review.review(history, pending)
    assert original == (history, pending)
    text = json.dumps(result, ensure_ascii=False) + review.markdown(result)
    for marker in ("private", STAMP, "visa_electron", REQ, "rpc error", "tool_call", "pod_name"):
        assert marker not in text
    return result


@pytest.mark.parametrize("card", [True, False])
def test_only_visible_positions_and_independent_lower_bounds(card):
    note = _check(*_scenario(card))
    assert note["state"] == "verify_scope" and note["turn"] == 2
    assert note["field"] == "root_causes.1.explains"
    src = note["source"]
    assert src["issued"] == src["returned"] == 1
    assert src["count"] == (1 if card else 4)
    assert src["completion_lines"] == ([2] if card else [2, 4, 6, 8])
    assert src["omitted"] == 3 and src["visible_from"] == 2
    assert note["measurement"] == {
        "slow": 14,
        "http_5xx": int(card),
        "slow_outside_checkout_min": 6,
        "slow_without_http_5xx_min": 14 - int(card),
        "slow_checkout_not_failed_min": 4 - int(card),
    }
    text = review.markdown(note)
    assert "不能相加" in text and "不能单独证明" in text and "监控窗口" in text
    assert not review.markdown(None)


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize(
    "damage",
    [
        "no_primary",
        "primary",
        "unknown",
        "alternative",
        "contradiction",
        "confidence",
        "uncertain",
        "one_more",
        "nonzero",
        "qualified",
        "no_user",
        "competing",
        "missing_summary",
        "echo",
        "second_answer",
        "wrong_name",
        "signature",
        "no_response",
        "pause",
        "refusal",
    ],
)
def test_keep_uncertain_answers_and_payloads_untouched(card, damage):
    history, report = _scenario(card)
    first, second = report["root_causes"]
    extras = {}
    if damage == "no_primary":
        first["role"] = "secondary"
    if damage == "primary":
        second["role"] = "primary"
    if damage == "unknown":
        second["object"] = "unidentified"
    if damage == "alternative":
        second["object"] = "frontend and paymentservice"
    if damage == "contradiction":
        first["object"] = second["object"]
    if damage == "confidence":
        second["confidence"] = "low"
    if damage == "uncertain":
        second["explains"] = "可能" + second["explains"]
    if damage == "one_more":
        report["root_causes"].append(deepcopy(second))
    if damage == "nonzero":
        second["explains"] = second["explains"].replace("贡献为 0", "贡献为 1").replace("贡献 0", "贡献 1")
    if damage == "qualified":
        second["explains"] += "但可能增加耗时"
    if damage == "no_user":
        history.pop(0)
    if damage == "competing":
        history.insert(1, deepcopy(history[0]))
    if damage == "missing_summary":
        history[0]["content"] = history[0]["content"].splitlines()[0]
    if damage == "echo":
        history[-1]["content"] = history[-1]["content"].replace("boutique", "private", 1)
    if damage == "second_answer":
        extras["content"] = (
            "\x60\x60\x60json\n{}\n\x60\x60\x60\n\x60\x60\x60json\n" + json.dumps(report) + "\n\x60\x60\x60"
        )
    if damage == "wrong_name":
        history[-1]["name"] = "another"
    if damage == "signature":
        extras["thought_signature"] = "private"
    if damage == "no_response":
        history.pop()
    if damage == "pause":
        history[-2]["pending_approval"] = False
    if damage == "refusal":
        extras["provider_specific_fields"] = {"refusal": "no"}
    assert _check(history, report, **extras) is None


@pytest.mark.parametrize(
    "case",
    [
        "order",
        "page",
        "query",
        "time",
        "other_status",
        "conflict",
        "abbreviated",
        "two",
        "repeat",
        "wrong_method",
        "wrong_session",
    ],
)
def test_refusal_needs_a_unique_ordered_same_page_pair(case):
    err, done = _card()
    if case == "query":
        err[REQ] = "private-other"
    if case == "time":
        err["timestamp"] = STAMP + "001Z"
    if case == "other_status":
        done[CODE] = 502
    if case == "abbreviated":
        err["error"] = "private " + _CARD
    if case == "wrong_method":
        err[METHOD] = done[METHOD] = "GET"
    if case == "wrong_session":
        err["session"] = "private-sibling"
    pages = [_page(err, done)]
    if case == "order":
        pages = [_page(done, err)]
    if case == "page":
        pages = [_page(err), _page(done)]
    if case == "two":
        pages.append(_page(*_card("private-other")))
    if case == "conflict":
        pages.append(_page({**done, CODE: 200}))
    if case == "repeat":
        pages.append(_page(err, done))
    assert bool(_check(*_scenario(True, *pages))) == (case == "repeat")


@pytest.mark.parametrize("reverse", [True, False])
def test_positions_are_mapped_by_identity_even_if_replies_reordered(reverse):
    history, report = _scenario(True, _page(*_card()), _page(*_group(5, 6, 7)))
    user, first, a, second, b = history
    first["tool_calls"].extend(second["tool_calls"])
    note = _check([user, first, *([b, a] if reverse else [a, b])], report)
    assert note["source"]["issued"] == 1 and note["source"]["returned"] == 1 + int(reverse)
    assert note["turn"] == note["source"]["visible_from"] == 2


@pytest.mark.parametrize(
    "pages",
    [
        [_page(*_group(2, 3, 4))],
        [_page(*_group(4, 4, 5, 5)), _page(*_group(12, 12, 13, 13, start=5))],
        [_page(*_group(2, 3, 4, 5))],
        [_page(*_group(2, 3)), _page(*_group(4, 4, start=2))],
    ],
)
def test_no_cart_evidence_from_neighbors_or_arbitrary_window(pages):
    assert _check(*_scenario(False, *pages)) is None
