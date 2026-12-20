"""A retained review position need not identify a drift event."""

import json
from copy import deepcopy

import pytest
from latency_qualification_replay import _LOCATIONS, _PLAIN, _SCOPED, _place
from test_decision_preview_observer import _walk
from test_decision_scope import _scenario
from test_latency_sensitivity import case
from test_series_edit import root

from scripts import decision_previews as cli
from triage import (
    decision_drift,
    decision_review,
    decision_scope,
    frontend_failures,
    latency_context,
    symptom_scope,
    trajectory,
)


def inspect(card, where, text):
    h, r = _scenario(card)
    p = _place(r, where, text)
    old = deepcopy((h, p))
    messages = [*h, p]
    check = decision_review.review(messages).get("symptom_check")
    step = decision_drift.pending(messages, compacted=False)
    actor, _ = _walk(messages, "answer", h[0]["content"], evidence=True)
    assert (h, p) == old
    rec = case(card)
    rec["result"] = rec["messages"][-1]["content"] = _place(json.loads(rec["result"]), where, text)["content"]
    t = trajectory.review(rec)
    v = symptom_scope.inspect(rec, t, frontend_failures.evidence(rec, t["events"]))
    assert v["measurement"]["slow"] == 14
    events = [e for e in step["events"] if e["kind"] == "scope_conflict"]
    assert bool(events) == ("answer_evidence" in step)
    return check, events, actor, v


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("where", _LOCATIONS)
@pytest.mark.parametrize("text", (*_SCOPED, *_PLAIN))
def test_the_existing_seventy_cases_also_gate_the_event_and_explanation(card, where, text):
    check, events, actor, scope = inspect(card, where, text)
    location = actor.scope_location
    assert location["field"] == check["field"] == "root_causes.1.explains"
    scoped = text in _SCOPED
    assert bool(check.get("qualified")) == bool(location.get("qualified")) == scoped
    assert bool(scope.get("qualified")) == actor.wording_hint_only == scoped
    assert bool(events) == bool(scope["separate"]) == bool(actor.alert) == (not scoped)
    outputs = [
        decision_scope.markdown(check),
        symptom_scope.markdown(scope),
        "\n".join(cli._why({**location, "run": None, "hint_only": actor.wording_hint_only})),
    ]
    for out in outputs:
        assert (latency_context.QUALIFIED in out) == scoped
        assert text not in out
        if scoped:
            assert "单独证明" not in out and "不能证明" not in out and "建议把伴随现象单列" not in out


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize(
    "text", ["下面的结论作废。", "以下报告仅供示例。", "撤回以下诊断。", "The following report is withdrawn."]
)
def test_explicit_retraction_has_no_current_scope_location_or_event(card, text):
    check, events, actor, view = inspect(card, "preface", text)
    assert not check and not actor.scope_location and not events
    assert not actor.alert and not actor.wording_hint_only
    assert not view["separate"] and "qualified" not in view


@pytest.mark.parametrize(
    "text",
    [
        "上一版已撤回。本次结论如下。",
        "移除缓存后商品页 P50 保持不变。",
        "退货服务已作废旧报告。",
        "这些记录来自前端。移除缓存后 P50 保持不变。",
    ],
)
def test_other_decisions_and_unrelated_statistics_do_not_silence_the_check(text):
    check, events, actor, scope = inspect(True, "preface", text)
    assert len(events) == 1 and "qualified" not in check and actor.scope_location and scope["separate"]


def test_independent_median_error_in_same_turn_remains_visible_and_first():
    history, report = _scenario(False)
    report["root_causes"][0] = root(role="primary")
    pending = _place(report, "preface", _SCOPED[1])
    msgs = [*history, pending]
    assert decision_review.review(msgs)["symptom_check"]["qualified"]
    view = decision_drift.locate(msgs, compacted=False)
    (e,) = view["first"]
    assert (e["kind"], e["turn"], e["field"]) == ("median_conflict", 2, "root_causes.0.explains")
    assert (e["reported_ms"], e["median_ms"]) == (157, 173)


def test_no_cross_field_or_private_context():
    history, report = _scenario(True)
    report["root_causes"][0]["evidence"] = ["移除这些记录", "P50 为 482 毫秒"]
    pending = _place(report, "preface", "分析完成。")
    pending["reasoning_content"] = _SCOPED[0] + "\n下面的结论作废。"
    events = decision_drift.pending([*history, pending], compacted=False)["events"]
    assert [e["kind"] for e in events] == ["scope_conflict"]


@pytest.mark.parametrize("withdrawn", [False, True])
def test_local_review_does_not_reintroduce_an_unqualified_claim(tmp_path, withdrawn):
    from scripts import trajectory_review

    raw = case(True)
    wording = "下面的结论作废。" if withdrawn else _SCOPED[0]
    raw["result"] = raw["messages"][-1]["content"] = _place(json.loads(raw["result"]), "preface", wording)[
        "content"
    ]
    src = tmp_path / "incident.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    out = tmp_path / "batch"
    trajectory_review.prepare(src, out)
    local = out / "local"
    (ticket,) = json.loads((local / "index.json").read_bytes())
    detail = (local / ticket / "review.md").read_text(encoding="utf8")
    assert "监控数字能解释到哪里" in detail
    assert "建议把伴随现象单列" not in detail
    assert (latency_context.QUALIFIED in detail) is not withdrawn
    assert (local / "scope.md").exists() is not withdrawn
    assert "复核次因对延迟的贡献" not in (local / "overview.md").read_text(encoding="utf8")
    assert wording not in detail
    assert json.loads(src.read_bytes()) == raw


def test_example_notice_in_the_context_cli_does_not_locate_a_failure(tmp_path):
    from test_decision_context_cli import _payload
    from test_dispatch_review_cli import _invoke, _json

    payload = _payload(True)
    msg = payload["messages"][-1]
    msg["content"] = "以下仅供示例\n" + msg["content"]
    note = _json(tmp_path, payload, "--answer-context")["reviews"]
    assert note == [{"version": 1, "state": "check_preamble", "turn": 2, "preview": None}]
    text = _invoke(tmp_path, payload, "--answer-context").stdout.decode()
    assert "撤回或示例说明" in text and "未关联失败记录" in text
    assert all(word not in text for word in ("private", "拒卡", "root_causes", "贡献写为零"))
