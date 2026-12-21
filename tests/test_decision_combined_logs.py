"""Combined frontend claims stay separate from editable denials and numeric false hits."""

from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_decision_log_scope import _decision
from test_decision_scope import _card, _scenario
from test_decision_status import _HIT, _ID, _TIME, line, sample
from test_log_funnel import POD
from test_visible_failures import CODE

from triage import decision_log_scope as scope
from triage import visible_claims, wording

BOTH = "日志无错误、无 500"


def _incidental():
    return sample(line(), line(_TIME.replace("500", "417"), _HIT))[1]


def test_two_spans_do_not_grant_a_single_phrase_edit():
    text = "CPU 20m；" + BOTH + "，耗时 12ms。"
    target = f"boutique/Deployment/frontend（{POD}）"
    page = _incidental()
    (check,) = _decision(*_scenario(True, page), why=text, obj=target)
    assert not visible_claims.denial(text) and not wording._LOG.search(text)
    assert check["kind"] == "partial_display"
    assert text[slice(*check["span"])] == BOTH
    assert text[slice(*check["clauses"]["errors"])] == "日志无错误"
    assert text[slice(*check["clauses"]["http_500"])] == "无 500"
    assert check["numeric"] == [{"issued": 1, "fields": {"timestamp": 1, "request_id": 1}}]
    rendered = scope.describe(check)
    assert all(marker in rendered for marker in ("时间戳 1 行", "请求编号 1 行", "仍未知", "显示 2/3 行"))
    assert not any(marker in rendered for marker in ("行返回 500", _ID, _TIME, _HIT, POD, "private"))
    assert not _decision(*_scenario(True, page), why=text, obj="frontend-other")


@pytest.mark.parametrize("mode", ["status", "other", "empty", "complete", "bare", "conflict", "out-of-scope"])
def test_unusable_or_unrelated_text_cannot_locate_the_pair(mode):
    row = sample(line(**{CODE: 500}))[1]
    missing = sample(line(message="request complete"))[1]
    opts = {
        "status": [row],
        "other": [sample(line(message="500 in body"))[1]],
        "empty": [missing],
        "complete": [sample(available=1)[1]],
        "bare": [_page("illustrative", omitted=9)],
        "conflict": [_page(_card()[0]), _page(_card()[1])],
        "out-of-scope": [_page(_card()[0], {**_card()[1], CODE: 503})],
    }
    hits = _decision(*_scenario(True, *opts[mode]), why=BOTH)
    if mode in ("conflict", "out-of-scope"):
        (hit,) = hits
        assert BOTH[slice(*hit["span"])] == ("无 500" if mode == "conflict" else "日志无错误")
        assert "clauses" not in hit
    else:
        assert not hits


@pytest.mark.parametrize(
    "why",
    [
        "如果" + BOTH + "，则恢复",
        "只看前端日志无错误、无 500",
        "只查样本，" + BOTH,
        "日志无错误、无 500 ms 请求",
        "日志无错误、无 5000",
        "日志无错误、无 500？",
        "前班说“" + BOTH + "”",
        "本次展示的日志无错误、无 500",
        BOTH + "，结论已撤回。",
        BOTH + "，另有 paymentservice 报错",
        "日志无错误、无 500，日志另查",
    ],
)
def test_conditions_units_other_objects_or_retractions(why):
    assert not _decision(*_scenario(True, _incidental()), why=why)
    assert not _decision(*_scenario(True), why=why)


def test_full_request_pair_outweighs_a_numeric_page_independent_of_order():
    bad = _page(*_card())
    other = _incidental()
    for pages, index in (((other, bad), 2), ((bad, other), 1)):
        (note,) = _decision(*_scenario(True, *pages), why="日志中没有报错，无 HTTP 500 响应")
        assert note["kind"] == "visible_pair"
        assert note["measure"] == "errors_and_http_500"
        assert note["pages"][0]["issued"] == index and "numeric" not in note
        assert "第 2 行返回 500" in scope.describe(note)


def test_numeric_page_is_bound_to_the_issued_number_and_verified_reply():
    h, r = _scenario(True, _page("private", omitted=10), _incidental())
    user, a, x, b, y = h
    first = deepcopy(a)
    first["tool_calls"].extend(b["tool_calls"])
    (note,) = _decision([user, first, y, x], r, why=BOTH)
    assert note["numeric"][0]["issued"] == 2
    assert "发出 #2，第 2 轮可见" in scope.describe(note)
    assert "另有 1 页" in scope.describe(note)
    assert not _decision([user, a, x], r, why=BOTH)
    assert not _decision([user, first, dict(y, status="error"), x], r, why=BOTH)


@pytest.mark.parametrize("why", ["重启时 ，" + BOTH, "高耗时 ，" + BOTH, BOTH + "，耗时 待确认"])
def test_time_qualification_is_not_a_numeric_observation(why):
    assert not _decision(*_scenario(True, _incidental()), why=why)


def test_numeric_duration_before_denials_preserves_original_offsets():
    why = "耗时 12.5 ms， " + BOTH
    (note,) = _decision(*_scenario(True, _incidental()), why=why)
    assert why[slice(*note["clauses"]["http_500"])] == "无 500"


def test_removing_the_matching_page_is_different_from_removing_another_limited_page():
    import json

    from scripts import drift_log_scope as audit

    history, report = _scenario(True, _page("private", omitted=10), _incidental())
    report["not_causes"] = [{"object": "frontend", "why": BOTH}]
    pending = {"role": "assistant", "content": json.dumps(report, ensure_ascii=False)}
    (note,) = scope.review(history, pending)
    assert audit._numeric_controls(history, pending, note) == 2
