"""Only evidence positions, never the private draft, can cross the CLI boundary."""

import json
from copy import deepcopy

import pytest
from test_decision_qualification import _pending
from test_decision_previews import _run
from test_decision_scope import _scenario
from test_dispatch_review_cli import _invoke, _json

from triage import decision_scope, decision_text


def _payload(card):
    history, report = _scenario(card)
    target = report["root_causes"][1]["object"]
    report["not_causes"] = [
        {"object": target, "why": "private-reason 对延迟无影响。"},
        {"object": "frontend", "why": "private-second 无贡献。"},
    ]
    pending = _pending(report, True)
    pending["content"] = "private-preamble\n影响仍需核对，贡献为 0？\n" + pending["content"]
    pending["reasoning_content"] = "private-reasoning"
    return {"prompt": history[0]["content"], "messages": [*history, pending]}


def test_both_cli_views_mark_evidence_and_summary_without_echoing_them(tmp_path):
    history, report = _scenario(True)
    report["root_causes"][1]["evidence"] = ["private-data 与延迟无关"]
    report["explanation"] = "private-summary 与下单延迟无关"
    payload = {"prompt": history[0]["content"], "messages": [*history, _pending(report, True)]}
    for output in (
        _invoke(tmp_path, payload, "--answer-context"),
        _run(json.dumps(payload).encode(), "--evidence"),
    ):
        assert output.returncode == 0 and not output.stderr
        text = output.stdout.decode()
        assert "root_causes.1.evidence" in text and "`explanation`" in text
        assert "与延迟无关" in text and "private-" not in text


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("with_counter", [True, False])
def test_report_preserves_scope_and_only_exports_markers(tmp_path, card, with_counter):
    payload = _payload(card)
    messages = payload["messages"]
    prefix, pending = messages[:-1], deepcopy(messages[-1])
    note = decision_scope.review(prefix, pending)
    proposal = decision_text.preview(prefix, pending, prompt=payload["prompt"])
    if with_counter:
        messages[-1]["token_count"] = 3721
    data = _json(tmp_path, payload, "--answer-context")
    assert data == {
        "version": 1,
        "mode": "answer_context",
        "runs": 1,
        "readable": 1,
        "supported": 1,
        "previews": 1,
        "reviews": [{**note, "preview": proposal.summary}],
    }
    plain = (
        _invoke(tmp_path, payload, "--answer-context", "--turn", "2").stdout.decode().replace("\r\n", "\n")
    )
    assert decision_scope.markdown(note).strip() in plain
    assert "正文第 2 行涉及零贡献" in plain and "无法核实资源身份" in plain
    assert "not_causes.0.why" in plain and "其他服务" in plain
    for phrase in ("visa_electron", "无法量化", "private-", "GET /cart 返回 500。监控摘要", "解释 1 个 HTTP"):
        assert phrase not in plain + json.dumps(data, ensure_ascii=False)
    messages.extend([{"role": "user", "content": "private-later"}])
    assert _json(tmp_path, payload, "--answer-context", "--turn", "2") == data


@pytest.mark.parametrize("mode", ["prompt", "signed", "counter", "missing_claim", "broken", "withdraw"])
def test_separate_notice_from_actual_wording_eligibility(tmp_path, mode):
    payload = _payload(True)
    msg = payload["messages"][-1]
    if mode == "prompt":
        payload["prompt"] += " different"
    if mode == "signed":
        msg["provider_specific_fields"] = {"signature": "private-signature"}
    if mode == "counter":
        msg["content"] = msg["content"].replace("解释 1 个 HTTP 500", "解释 2 个 HTTP 500")
    if mode == "missing_claim":
        msg["content"] = msg["content"].replace("贡献为 0", "贡献为 1")
    if mode == "broken":
        msg["content"] = "{"
    if mode == "withdraw":
        msg["content"] = "以下仅供示例\n" + msg["content"]
    data = _json(tmp_path, payload, "--answer-context")
    assert data["readable"] == int(mode != "broken")
    assert data["supported"] == int(mode not in ("broken", "signed"))
    assert data["previews"] == 0
    if mode in ("prompt", "withdraw"):
        assert len(data["reviews"]) == 1 and data["reviews"][0]["preview"] is None
        assert "不足以生成" in _invoke(tmp_path, payload, "--answer-context").stdout.decode()
    for review in data["reviews"]:
        assert review["preview"] is None


@pytest.mark.parametrize(
    "mode", ["none", "blank", "array", "extra", "duplicate", "token_count", "no_messages", "object", "other"]
)
def test_only_an_explicit_question_and_visible_message_array(tmp_path, mode):
    payload = _payload(False)
    if mode == "none":
        del payload["prompt"]
    if mode == "blank":
        payload["prompt"] = " "
    if mode == "array":
        payload = payload["messages"]
    if mode == "extra":
        payload["grade"] = "private-score"
    if mode == "duplicate":
        payload = b'{"prompt":"private-1","prompt":"private-2","messages":[]}'
    if mode == "token_count":
        payload["messages"][-1]["token_count"] = False
    if mode == "no_messages":
        del payload["messages"]
    if mode == "object":
        payload["messages"] = {"not": "private-array"}
    if mode == "other":
        payload["prompt"] = ["private-no"]
    proc = _invoke(tmp_path, payload, "--answer-context")
    assert proc.returncode == 2 and not proc.stdout


@pytest.mark.parametrize(
    "args",
    [
        ("--answer-scope",),
        ("--cart-claim",),
        ("--compare-replies",),
        ("--cart-check", "x"),
        ("--static-checks",),
        ("--turn", "1"),
        ("--jsonl",),
    ],
)
def test_mutually_exclusive_modes(tmp_path, args):
    proc = _invoke(tmp_path, _payload(True), "--answer-context", *args)
    assert proc.returncode == 2 and not proc.stdout
