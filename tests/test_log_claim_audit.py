"""The count of visible failures is independent of language and admission policy."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_log_claim import _answer, _page
from test_symptom_scope import fixture

from scripts import log_claim_audit as study


def _record(monitor, *, code=500, **kw):
    messages = _answer([_page(code)], **kw)
    if monitor is not None:
        messages = fixture(monitor)[0]["messages"] + messages
    return {"messages": messages, "result": messages[-1]["content"]}


@pytest.mark.parametrize("monitor", [None, False, True])
@pytest.mark.parametrize("code", [200, 500])
def test_report_acceptance_does_not_change_the_visible_rows(monitor, code):
    raw = _record(monitor, code=code)
    before = deepcopy(raw)
    flags, counts, style = study._inspect(raw)
    assert raw == before
    assert style == "bare" and flags["bare_strict_v4"] == 1
    assert flags["visible_http_500"] == int(code == 500)
    assert flags["matching_wording"] == counts["http_denials_direct_frontend"] == 1
    assert flags["candidate_and_wording"] == flags["wire_candidate"] == 0
    assert flags["visible_and_no_checked_monitor"] == int(monitor is None and code == 500)
    assert flags["visible_and_positive_monitor"] == int(monitor is True and code == 500)
    assert flags["visible_and_zero_monitor"] == int(monitor is False and code == 500)
    assert not any(w in repr((flags, counts)) for w in ("private", "2025-", "未定位"))


@pytest.mark.parametrize("framing", ["fenced", "malformed"])
def test_measure_filter_independently_of_claim_syntax(framing):
    raw = _record(None)
    block = raw["result"] if framing == "fenced" else "{"
    fence = chr(96) * 3
    raw["messages"][-1]["content"] = raw["result"] = f"说明\n{fence}json\n{block}\n{fence}"
    flags, _, style = study._inspect(raw)
    assert style == "fenced" and flags["visible_http_500"] and not flags["bare_strict_v4"]
    assert flags["strict_v4"] == flags["readable"] == flags["matching_wording"] == int(framing == "fenced")


@pytest.mark.parametrize("why", ["本次日志中没有 HTTP 500", "日志中无错误", "日志报错", "没有证据"])
def test_direct_target_and_log_words_do_not_imply_http_denial(why):
    flags, counts, _ = study._inspect(_record(None, why=why))
    assert counts["direct_frontend"] == 1 and counts["direct_mentions_logs"] == int("日志" in why)
    assert not flags["matching_wording"]


def test_grouped_object_and_count_mentions_cannot_be_called_counterexamples():
    raw = _record(False, obj="frontend 和 cartservice")
    report = json.loads(raw["result"])
    report["root_causes"] = [
        {"role": "primary", "object": "cartservice", "cause": "0 个 500", "evidence": ["另有 3 次 HTTP 500"]},
        {"role": "primary", "object": "frontend", "cause": "耗时 500ms"},
        {"role": "secondary", "object": "frontend", "cause": "1 个 HTTP 500"},
    ]
    counts = study._wording(report)
    assert counts["primary"] == 2 and counts["primary_count_mentions"] == 1
    assert counts["mentions_frontend"] == counts["http_denials_any_object"] == 1
    assert counts["direct_frontend"] == counts["http_denials_direct_frontend"] == 0


@pytest.mark.parametrize("failure", ["mismatch", "compacted", "token", "receipt"])
def test_do_not_reconcile_invalid_history(failure):
    raw = _record(None)
    if failure == "mismatch":
        raw["result"] = "different"
    elif failure == "compacted":
        raw["num_compactions"] = 1
    elif failure == "token":
        raw["messages"][-1]["token_count"] = True
    else:
        raw["messages"][-2]["tool_call_id"] = "unknown"
    with pytest.raises(study.dispatch_review._INVALID):
        study._inspect(raw)
