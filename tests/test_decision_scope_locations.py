"""A missing independent prompt disables wording previews, not lookup of visible evidence."""

import json

import pytest
from test_decision_previews import _check, _run
from test_decision_qualification import _pending
from test_decision_scope import _card, _group, _page, _scenario

from triage import decision_previews


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("prompt", ["original", "missing", "wrong"])
@pytest.mark.parametrize("evidence", [True, False])
def test_evidence_does_not_change_preview_eligibility(scope, card, prompt, evidence):
    history, report = _scenario(card)
    value = {"original": history[0]["content"], "wrong": "private", "missing": None}[prompt]
    note = _check([*history, _pending(report, True)], prompt=value, scope=scope, evidence=evidence)
    allowed = prompt == "original"
    assert bool(note["answer"]) == allowed
    assert note["wording_hint_only"] != allowed
    if allowed and not evidence:
        assert "scope_location" not in note
        return
    location = note["scope_location"]
    assert location["field"] == "root_causes.1.explains" and location["turn"] == 2
    assert location["kind"] == ("card_rejection" if card else "http_500_burst")
    assert location["error_line"] == (1 if card else None)
    assert location["source"] == {
        "issued": 1,
        "returned": 1,
        "visible_from": 2,
        "completion_lines": [2] if card else [2, 4, 6, 8],
        "omitted": 3,
    }
    assert location["measurement"]["slow_checkout_not_failed_min"] == 4 - int(card)
    assert "span" not in location


@pytest.mark.parametrize("reverse", [True, False])
def test_no_draft_required_to_find_a_page_returning_in_different_order(reverse):
    history, report = _scenario(True, _page(*_card()), _page(*_group(5, 6, 7)))
    user, first, a, second, b = history
    first["tool_calls"].extend(second["tool_calls"])
    rows = [user, first, *([b, a] if reverse else [a, b]), _pending(report, True)]
    data = json.dumps(rows).encode()
    out = _run(data, "--json")
    assert out.returncode == 0 and not out.stderr
    note = json.loads(out.stdout)
    assert note["wording_hint_only"] == 1 and not note["reviews"] and note["selected"] == 0
    (check,) = note["scope_checks"]
    assert check["hint_only"] and check["run"] is None
    assert check["source"]["issued"] == 1 and check["source"]["returned"] == 1 + int(reverse)
    text = _run(data).stdout.decode("utf8")
    assert "只复核证据" in text and "错误行 1，完成行 2" in text
    assert f"第 1 次调用，第 {1 + int(reverse)} 个回包" in text
    assert "支付处理名额" in text and "购物车" not in text
    for secret in ("private", "visa_electron", "shippingservice", "paymentservice", "rpc error", "tool_call"):
        assert secret not in text + repr(note)


def test_verified_cart_preview_and_check_are_counted_once():
    history, report = _scenario(False)
    data = json.dumps(
        {"messages": [*history, _pending(report, True)], "prompt": history[0]["content"]}
    ).encode()
    original = json.loads(_run(data, "--json").stdout)
    detailed = json.loads(_run(data, "--json", "--evidence").stdout)
    (check,) = detailed.pop("scope_checks")
    assert not check["hint_only"] and original == detailed and original["selected"] == 1
    text = _run(data, "--evidence").stdout.decode("utf8")
    assert "有措辞预览" in text and "完成行 2、4、6、8" in text and "另有 3 行未展示" in text
    assert "购物车" in text and "支付处理名额" not in text and "不能相加" in text
    assert "错误行" not in text and "shippingservice" not in text


def test_no_evidence_if_instructions_change_or_the_user_had_qualified_the_claim():
    history, report = _scenario(True)
    pending = _pending(report, True)
    changed = [*history, {"role": "user", "content": "private"}, pending]
    assert not (_check(changed, evidence=True) or {}).get("scope_location")
    report["root_causes"][1]["explains"] += "但可能增加耗时"
    note = _check([*history, _pending(report, True)], evidence=True)
    assert not note["wording_hint_only"] and "scope_location" not in note
    assert _check([*history, pending], evidence=1) is None
