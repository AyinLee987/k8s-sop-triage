"""Only a concrete draft premise and its own evidence warrant a targeted question."""

import json
from copy import deepcopy

import pytest
from test_catalog_coach import FRONT, POD, A, B, C, live
from test_catalog_scope import GAP, OWNER
from test_product_route_review import FENCE, PREMISE

from triage import catalog_answer as answer

_CALL = OWNER.replace("2 次", "1 次")
_GAP = GAP.replace("2 次", "1 次")
_OBJ = "boutique/pod/" + POD


def draft(phrase=_CALL, *, body=None, obj=_OBJ, extra=False, excluded=True, other=False):
    target = {"object": obj, "why" if excluded else "cause": "未确认"}
    excluded_items = [target] if excluded else []
    if extra:
        excluded_items.append({"object": "recommendationservice", "why": "未确认"})
    if other:
        excluded_items.append({"object": "productcatalogservice", "why": _CALL})
    data = {
        "root_causes": [] if excluded else [target],
        "not_causes": excluded_items,
        "unexplained": [] if phrase is None else [phrase],
    }
    result = json.dumps(data, ensure_ascii=False)
    if body:
        result = f"{body}\n{FENCE}json\n{result}\n{FENCE}"
    return {"role": "assistant", "content": result}


def route(**kw):
    return draft(None, body="说明\n" + PREMISE, **kw)


@pytest.mark.parametrize("phrase", [_CALL, _GAP, _GAP + "，还需要同一请求的分段证据"])
@pytest.mark.parametrize("excluded", [False, True])
def test_check_owner_only_when_specific_message_source_and_pod_agree(phrase, excluded):
    h, pending = live(), draft(phrase, excluded=excluded)
    untouched = deepcopy([h, pending])
    note = answer.review(h, pending)
    assert note["kind"] == "caller"
    assert note["turn"] == 4 and note["visible_from"] == 3
    assert note["field"] == "unexplained.0" and note["items"] == 1
    assert note["related"] == ("not_causes.0" if excluded else "root_causes.0")
    assert note["lists"]["issued"] == 2 and "frontend" not in note
    text = answer.describe(note)
    assert "frontend" in text and "GetProduct" in text and "ListProducts" in text and "若" in text
    assert all(part in text for part in ("同一商品页请求", "ListRecommendations", "当前商品", "起止", "状态", "复现"))
    assert answer.review(h[:2], pending) is None
    assert answer.review(h[:4], pending) == dict(note, turn=3)
    assert [h, pending] == untouched


def test_specific_route_and_release_without_inference_of_ownership():
    h = live()
    pending = route(obj="recommendationservice")
    note = answer.review(h, pending)
    assert note["kind"] == "product_route" and note["line"] == 2
    assert note["field"] == "preamble" and note["related"] == "not_causes.0"
    assert note["frontend"]["issued"] == 3 and note["interior"] == 2 and note["visible_from"] == 4
    text = answer.describe(note)
    assert "正文第 2 行" in text and "返回列表" in text and "不能确认" in text
    assert answer.review(h[:4], pending) is None
    assert answer.review(h, route(excluded=False)) is None


@pytest.mark.parametrize("pending", [draft(), route()])
@pytest.mark.parametrize("at", [1, 3, 5])
def test_missing_reply_and_unrelated_front_page(pending, at):
    h = live()
    h[at].update(status="error", content="")
    note = answer.review(h, pending)
    assert bool(note) == (at == 5 and pending == draft())


@pytest.mark.parametrize("pending", [draft(), route()])
def test_fixed_outputs_never_expose_messages_rows_or_tool_ids(pending):
    note = answer.review(live(), dict(pending, reasoning_content="SECRET-REASON"))
    rendered = answer.describe(note) + repr(note)
    assert note and "SECRET-REASON" not in rendered
    assert all(
        secret not in rendered
        for secret in (
            A,
            B,
            C,
            POD,
            FRONT,
            "private-",
            "timestamp",
            "1735689600",
            "tool_call_id",
            _CALL,
            PREMISE,
        )
    )
    assert answer.describe(None) == ""


@pytest.mark.parametrize(
    "pending",
    [
        draft(OWNER),
        draft(GAP),
        draft(_GAP + "，上述假设不成立"),
        draft(_GAP + "，实际由前端处理"),
        draft(_GAP + "。\n更正。"),
        draft("可能" + _CALL),
        draft("“" + _CALL + "”"),
        draft(_CALL + " 更正"),
        draft("frontend 调用 1 次 GetProduct。"),
        draft("通过推荐流程请求商品详情"),
        draft(_CALL, body=PREMISE),
        draft(extra=True),
        draft(other=True),
        draft(None, other=True),
        draft(obj=POD),
        draft(obj=_OBJ + "x"),
        draft(obj="other/pod/" + POD),
        draft(obj="recommendationservice"),
        draft(obj="recommendationservice（" + POD + "、" + POD + "z）"),
        draft(obj="frontend 与 recommendationservice"),
        route(extra=True),
        route(obj="other/service/recommendationservice"),
        route(obj="frontend"),
        route(obj="recommendationservice（" + POD + "z）"),
    ],
)
def test_ambiguous_or_corrected_claim_does_not_receive_a_question(pending):
    assert answer.review(live(), pending) is None


@pytest.mark.parametrize(
    "text",
    [
        "> " + PREMISE,
        "误区\n" + PREMISE,
        PREMISE + "\n更正，前面说错了。",
        "假设" + PREMISE,
        "不能认为" + PREMISE,
        "前文所述" + PREMISE,
        PREMISE + "\n" + PREMISE,
        "原文 " + PREMISE,
        "不认为" + PREMISE,
        "所以商品页基本不调 recommendation",
        "单个编号记录很少",
        "单 id 很少，因此无法判断商品页是否查询推荐",
    ],
)
def test_quote_retraction_or_uncertainty_is_not_a_premise(text):
    assert answer.review(live(), draft(None, body=text)) is None


@pytest.mark.parametrize(
    "change",
    [
        {"role": "user"},
        {"tool_calls": [{}]},
        {"token_count": 1},
        {"refusal": "x"},
        {"provider_specific_fields": {"refusal": "x"}},
        {"content": None},
        {"content": "{}"},
        {"content": "{broken"},
        {"content": route()["content"] + "\n" + route()["content"]},
    ],
)
def test_pending_has_to_be_one_unsigned_final_message(change):
    assert answer.review(live(), dict(draft(), **change)) is None


@pytest.mark.parametrize("excluded", [True, False])
def test_specific_reason_in_structured_item_must_belong_to_target(excluded):
    pending = draft(None, excluded=excluded)
    section, attr = ("not_causes", "why") if excluded else ("root_causes", "cause")
    obj = json.loads(pending["content"])
    obj[section][0][attr] = _CALL
    pending["content"] = json.dumps(obj)
    assert answer.review(live(), pending)["field"] == section + ".0." + attr
