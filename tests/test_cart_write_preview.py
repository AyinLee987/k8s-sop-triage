"""A timing question stays separate from the host's answer and tool preview slots."""

import json
from copy import deepcopy

import pytest
from test_cart_write_timing import (
    _CART,
    _FRONT,
    _GET,
    _ORDER,
    _POST,
    decision,
    empty,
    entry,
    front,
)
from test_decision_preview_observer import _walk
from test_decision_previews import _check, _run

from triage import cart_write_timing, decision_previews


def _review():
    return [
        {"role": "user", "content": "Review the status"},
        *entry(),
        *front(_GET, _ORDER, omitted=5),
        *empty(),
        decision(),
    ]


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("evidence", [True, False])
def test_separate_question_by_opt_in_only(scope, evidence):
    rows = _review()
    before = deepcopy(rows)
    actor, alerts = _walk(rows, scope, evidence=evidence)
    note = _check(rows, scope=scope, evidence=evidence)
    assert not alerts and not note["tool"] and not note["answer"]
    assert actor.cart_write_check == note.get("cart_write_check")
    assert bool(actor.cart_write_check) == evidence
    assert rows == before and not actor.active
    if evidence:
        assert actor.cart_write_check["turn"] == 4
        assert actor.cart_write_check["field"] == "root_causes.0.cause"
        assert actor.cart_write_check["form"] == "group"
        assert actor.cart_write_check["pages"][0]["lines"] == [1, 2]
    actor.inspect_choices(None)
    assert all(getattr(actor, k) is None for k in decision_previews.EVIDENCE_FIELDS)


@pytest.mark.parametrize("fault", ["qualified", "wrong_route", "post", "no_entry", "tools", "no_timing"])
def test_completions_and_unqualified_claims_silence_only_this_question(fault):
    rows = _review()
    if fault == "qualified":
        rows[-1] = decision(cause="加购已有入口，耗时仍待核实")
    if fault == "wrong_route":
        rows[-1] = decision(cause="GetCart 比 AddItem 慢 300ms")
    if fault == "post":
        rows[-1:-1] = front(_POST, cid="later")
    if fault == "no_entry":
        del rows[1:3]
    if fault == "no_timing":
        del rows[3:5]
    if fault == "tools":
        rows = rows[:-2]
    actor, _ = _walk(rows, "fields", evidence=True)
    assert actor.cart_write_check is None
    assert _check(rows, evidence=True) == _check(rows)


def test_cli_keeps_coordinates_private_values_and_roles_separate():
    raw = json.dumps(_review()).encode()
    old = json.loads(_run(raw, "--json").stdout)
    new = json.loads(_run(raw, "--json", "--evidence").stdout)
    (check,) = new.pop("cart_write_checks")
    assert new == old and new["selected"] == 0 and check["run"] is None
    message = _run(raw, "--evidence").stdout.decode()
    assert "加购耗时来自哪条完成记录" in message and "加购耗时来自哪条完成记录" not in _run(raw).stdout.decode()
    assert "调用 1、回包 1 第 1 行" in message and "调用 2、回包 2 第 1、2 行" in message
    assert "1 笔 GET /cart 和 1 笔 POST /cart/checkout" in message
    assert "5 行未展示" in message and "1 次前端查询返回空结果" in message
    assert "POST /cart 的 302" in message and "无法确定加购慢了多久" in message
    assert all(
        key not in message + str(check)
        for key in (_CART, _FRONT, "private", "hidden", "http.req", "userId", "productId", "2026-", "boutique/")
    )


def test_bounded_page_and_line_count_for_longer_queues():
    rows = _review()
    view = cart_write_timing.review(rows[:-1], rows[-1])
    view["entries"][0]["lines"] = list(range(1, 11))
    view["entries"] *= 6
    message = cart_write_timing.describe(view)
    assert "60 行加购入口" in message and "第 1、2、3、4、5、6 等行" in message
    assert message.count("回包 1 第") == 4
    assert cart_write_timing.describe(None) == ""
