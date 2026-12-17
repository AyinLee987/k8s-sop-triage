"""Only fixed reason codes and source coordinates may leave pending format checks."""

import json

import pytest
from test_diagnosis_draft import SUFFIX, answer, broken, early, example
from test_dispatch_review_cli import _invoke, _json

from triage import decision_format


def _messages(text):
    return [
        {"role": "user", "content": "private-ticket"},
        {"role": "assistant", "content": text, "reasoning_content": "private-reasoning"},
    ]


@pytest.mark.parametrize(
    "text,label",
    [
        (answer(json.dumps(example())), "没有发现"),
        (json.dumps(example()), "裸 JSON"),
        (answer(early()) + "\n" + SUFFIX, "协议标记"),
        (answer(broken()), "引号转义"),
        (answer(json.dumps(example())) + "\nprivate-after", "还有内容"),
        (answer("{}") + "\n" + answer(json.dumps(example())), "多个代码块"),
        ("private-narrative", "正文"),
        ("", "未找到"),
        ('{"root_causes":[{"object":"private-object"}]}', "批次不能提取"),
        ('{"root_causes":[],"not_causes":[{}]}', "轨迹复核不能"),
        ('{"root_causes":[{"private-secret":0},{}]}', "另有"),
        ('{"root_causes":[],"error":"private-reason"}', "明确返回错误"),
        ('{"root_causes":[],"finish_reason":"length"}', "未正常完成"),
    ],
)
def test_visible_answer_alone_is_enough_for_format_only(tmp_path, text, label):
    messages = _messages(text)
    note = decision_format.inspect(messages[-1])
    messages[-1]["token_count"] = 51
    result = _json(tmp_path, messages, "--answer-format")
    assert result["mode"] == "answer_format"
    assert result["reviews"] == [{"turn": 1, **note}]
    assert result["counts"]["supported_strict"] == int(bool(note["scope_supported"] and note["v4_filter"]))
    display = _invoke(tmp_path, messages, "--answer-format").stdout.decode()
    assert label in display
    for forbidden in ("private-", "sha256", "DSML", "段落保留", "外文引号", "frontend", "cartservice"):
        assert forbidden not in display + json.dumps(result, ensure_ascii=False)
    messages.append({"role": "user", "content": "private-changed"})
    assert _json(tmp_path, messages, "--answer-format", "--turn", "1") == result


@pytest.mark.parametrize(
    "mode", ["provider", "paused", "calls", "wrong_turn", "cache", "not_list", "unfinished"]
)
def test_format_cannot_make_an_incomplete_or_protected_message_eligible(tmp_path, mode):
    messages = _messages(answer(broken()))
    if mode == "provider":
        messages[-1]["provider_specific_fields"] = {"signature": "private-meta"}
    if mode == "paused":
        messages[-1]["approval_token"] = "private-key"
    if mode == "calls":
        messages[-1]["tool_calls"] = [{}]
    if mode == "wrong_turn":
        messages.pop()
    if mode == "cache":
        messages[-1]["token_count"] = False
    if mode == "not_list":
        messages = {"messages": messages}
    if mode == "unfinished":
        messages.insert(
            1,
            {
                "role": "assistant",
                "tool_calls": [{"id": "private-open", "function": {"name": "query", "arguments": "{}"}}],
            },
        )
    proc = _invoke(tmp_path, messages, "--answer-format")
    assert proc.returncode == 2 and not proc.stdout


@pytest.mark.parametrize(
    "args",
    [
        ("--answer-context",),
        ("--answer-scope",),
        ("--static-checks",),
        ("--cart-claim",),
        ("--jsonl",),
        ("--compare-replies",),
    ],
)
def test_separate_modes_without_changing_scope_requirements(tmp_path, args):
    messages = _messages(answer(broken()))
    proc = _invoke(tmp_path, messages, "--answer-format", *args)
    assert proc.returncode == 2 and not proc.stdout
    if args == ("--answer-scope",):
        assert _invoke(tmp_path, messages, *args).returncode == 2
