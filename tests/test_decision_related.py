"""No assumption that the rest of the report is consistent with a local wording edit."""

import json

import pytest
from test_decision_preview_observer import _model, _walk
from test_decision_previews import _check, _run
from test_decision_qualification import _pending
from test_decision_scope import _scenario

from triage import decision_previews, decision_text


def _case(card, frame=True):
    history, report = _scenario(card)
    report["root_causes"][0]["explains"] = "无影响"
    report["not_causes"] = [
        {"object": report["root_causes"][1]["object"], "why": "private"},
        {"object": "frontend", "why": "另一个问题是否没有直接贡献？"},
        {"object": "private", "secret": {"secret": "无影响"}},
        {"object": "frontend", "why": "private"},
    ]
    report["unexplained"] = ["无影响"]
    pending = _pending(report, frame)
    if frame:
        pending["content"] = "private\n贡献为０％的提法是否恰当？\n" + pending["content"]
    return history, pending


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("frame", [True, False])
def test_all_other_matches_follow_the_single_field_preview(card, frame):
    history, pending = _case(card, frame)
    prompt = history[0]["content"]
    preview = decision_text.preview(history, pending, prompt=prompt)
    assert preview
    evidence = _check([*history, pending], prompt=prompt, evidence=True)
    original = _check([*history, pending], prompt=prompt)
    related = evidence["answer"].pop("related")
    assert evidence["answer"] == original["answer"]
    assert related == {
        k: preview.summary["context"][k]
        for k in ("preamble", "items", "report")
        if preview.summary["context"][k]
    }
    assert related.get("preamble", []) == ([{"line": 2, "markers": ["zero"]}] if frame else [])
    assert related["report"] == {"unexplained": ["no_effect"]}
    assert [r["item"] for r in related["items"]] == [
        "root_causes.0",
        "not_causes.0",
        "not_causes.1",
        "not_causes.2",
    ]
    assert [r["reference"] for r in related["items"]] == [
        "other_service",
        "unresolved",
        "other_service",
        "unnamed",
    ]
    assert not related["items"][1]["markers"]
    assert related["items"][-1]["markers"] == {"other": ["no_effect"]}
    assert "secret" not in repr(related)


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("mode", ["original", "missing", "wrong"])
def test_observer_never_keeps_old_coordinates(scope, mode):
    history, pending = _case(True)
    prompt = {"original": history[0]["content"], "missing": None, "wrong": "private"}[mode]
    actor, items = _walk([*history, pending], scope, prompt, evidence=True)
    assert actor.scope_location["error_line"] == 1
    if mode == "original":
        assert actor.alert["related"]["items"] and items[-1] == actor.alert
    else:
        assert actor.wording_hint_only and not items and not actor.alert
    stale = _model(pending)
    assert actor.choose([], stale, compacted=False, tools=None) is stale
    assert not actor.wording_hint_only and not actor.scope_location and not actor.alert


def test_report_keeps_names_separate_and_never_prints_private_fields():
    history, pending = _case(False)
    data = json.dumps({"messages": [*history, pending], "prompt": history[0]["content"]}).encode()
    output = _run(data, "--evidence")
    assert output.returncode == 0 and not output.stderr
    body = output.stdout.decode("utf8").split("## 改一处以后还要核对哪里")[1]
    assert "前文第 2 行提到贡献为零" in body
    assert "root_causes.0.explains" in body and "root_causes.1" not in body
    assert "另一服务" in body and "仅名称相关" in body and "不能直接判作矛盾" in body
    assert "not_causes.1.why" in body and "其他字段" in body and "unexplained" in body
    for key in ("private", "shippingservice", "frontend", "secret", "not_causes.3", "visa_electron"):
        assert key not in body
    assert "改一处以后" not in _run(data).stdout.decode("utf8")
