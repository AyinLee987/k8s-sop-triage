"""A count is a search hint. Only explicit coordinates support checking every member."""

import json
from copy import deepcopy

import pytest
from test_cart_burst import _group, _pair
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE
from test_visible_failures import STAMP

from triage import cart_claim

_RPC = "shippingservice.GetQuote"
_GET = "3 笔 GET /cart 返回 500"


def _msg(explains=_GET, **change):
    obj = {
        "root_causes": [
            {"object": "frontend", "role": "primary"},
            {
                "object": "shippingservice",
                "role": "secondary",
                "cause": PRIVATE,
                "explains": explains,
                **change,
            },
        ]
    }
    return {"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)}


def _review(prefix, msg):
    before = deepcopy((prefix, msg))
    view = cart_claim.review(prefix, msg)
    assert before == (prefix, msg)
    _safe(view)
    return view


def _safe(view):
    note = cart_claim.markdown(view)
    assert all(
        s not in note + json.dumps(view)
        for s in (PRIVATE, STAMP, "private-burst-", "private-browser", "http.req.id")
    )
    return note


@pytest.mark.parametrize(
    "statement",
    [
        _GET,
        "仅说明 3 个 GET /cart HTTP 500。",
        "解释了3次 GET /cart 返回500",
        "说明监控窗口之外的 3 个 /cart 500；对下单延迟贡献 0",
        "仅解释 17:01:01 的 3 个 /cart 500（在用户 30 秒监控窗口之外）",
    ],
)
@pytest.mark.parametrize("fence", [True, False])
def test_never_promote_a_count_to_a_proven_rpc_or_fault(statement, fence):
    prefix = messages(_page(*_group(2, 3, 4, 21)))
    draft = _msg(statement)
    if fence:
        draft["content"] = "note\n" + chr(96) * 3 + "json\n" + draft["content"] + "\n" + chr(96) * 3
    view = _review(prefix, draft)
    assert view["state"] == "count_only" and view["field"] == "root_causes.1.explains"
    assert view["reported_service"] == "shippingservice" and view["report_turn"] == 2
    assert view["source"]["completion_lines"] == [2, 4, 6]
    assert "不能据此认定是同一批" in cart_claim.markdown(view)
    assert "rpc" not in view and "other" not in view


@pytest.mark.parametrize(
    "bad",
    [
        "可能" + _GET,
        "不是" + _GET,
        "4 笔 GET /cart 返回 500",
        _GET + "ms",
        _GET + "?",
        _GET + "，待核",
        "3 笔 GET /cart/checkout 返回 500",
        "3 笔 POST /cart 返回 500",
        "03 笔 GET /cart 返回 500",
        "3 笔 GET /cart?x 返回 500",
    ],
)
def test_no_unsupported_link(bad):
    assert _review(messages(_page(*_group(10, 11, 12))), _msg(bad)) is None


@pytest.mark.parametrize(
    "case",
    [
        "count",
        "service",
        "ambiguous",
        "route",
        "approval",
        "pending",
        "signature",
        "refused",
        "malformed",
        "duplicate",
        "withdraw",
        "extra",
        "other",
    ],
)
def test_ambiguous_or_invalid_report_or_history_is_ignored(case):
    draft = _msg()
    pages = [_page(*_group(10, 11, 12))]
    if case == "count":
        pages.append(_page(*_group(31, 32, 33, start=9)))
    elif case == "service":
        draft = _msg(object="shippingservice、cartservice")
    elif case == "ambiguous":
        draft = _msg(confidence="low")
    elif case == "route":
        draft = _msg(cause="POST /cart")
    elif case == "approval":
        draft["pending_approval"] = False
    elif case == "pending":
        draft["tool_calls"] = [{}]
    elif case == "signature":
        draft["thought_signature"] = "opaque"
    elif case == "refused":
        draft["provider_specific_fields"] = {"refusal": PRIVATE}
    elif case == "malformed":
        draft["content"] += " trailing"
    elif case == "duplicate":
        obj = json.loads(draft["content"])
        obj["root_causes"][0]["explains"] = _GET
        draft["content"] = json.dumps(obj)
    elif case == "withdraw":
        draft["content"] = json.dumps({**json.loads(draft["content"]), "explanation": "撤回上面的解释。"})
    elif case == "extra":
        draft["content"] = json.dumps({**json.loads(draft["content"]), "actions": ["do"]})
    else:
        draft["role"] = "user"
    assert _review(messages(*pages), draft) is None


@pytest.mark.parametrize(
    "third,state,tallies",
    [
        (QUOTE, "consistent", (3, 0, 0)),
        (CART, "counterexample", (2, 1, 0)),
        (CONVERT, "counterexample", (2, 1, 0)),
        (PRIVATE, "incomplete", (2, 0, 1)),
        (None, "incomplete", (2, 0, 1)),
    ],
)
def test_counterexample_requires_positive_evidence_on_a_selected_line(third, state, tallies):
    err, done = _pair(3, 12, third or CART)
    rows = [*_group(10, 11), err if third else "noise", done, *_pair(4, 19, CONVERT)]
    prefix = messages(_page(*rows))
    before = deepcopy(prefix)
    result = cart_claim.check_call(prefix, issued=1, completion_lines=(4, 2, 6), rpc=_RPC)
    assert prefix == before
    assert result["state"] == state and tuple(result[k] for k in ("same", "other", "unknown")) == tallies
    assert ("不能将全部失败" in _safe(result)) == (state == "counterexample")
    assert _review(prefix, _msg())["state"] == "count_only"


@pytest.mark.parametrize(
    "edits",
    [
        {"issued": 2},
        {"issued": True},
        {"rpc": "other"},
        {"rpc": []},
        {"completion_lines": [2, 4, 4]},
        {"completion_lines": [2, 4]},
        {"completion_lines": [2, 4, True]},
        {"completion_lines": [2, 4, 6.0]},
        {"completion_lines": [2, 4, 8]},
        {"completion_lines": [2, 4, 5]},
        {"completion_lines": [2, 4, 6, 8]},
        {"completion_lines": "246"},
    ],
)
def test_no_guess_from_a_similar_location_or_subgroup(edits):
    prefix = messages(_page(*_group(10, 11, 12, 25)))
    args = {"issued": 1, "completion_lines": [2, 4, 6], "rpc": _RPC, **edits}
    assert cart_claim.check_call(prefix, **args) is None
