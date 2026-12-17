"""A reviewed wording change must leave every unrelated byte intact."""

import json
from copy import deepcopy

import pytest
from test_decision_qualification import _pending
from test_decision_scope import _scenario

from triage import (
    decision_context,
    decision_qualification,
    decision_text,
    holmes_io,
    trajectory,
)

TICKS = chr(96) * 3


def _apply(history, pending):
    prompt = history[0]["content"]
    before = deepcopy((history, pending))
    result = decision_text.preview(history, pending, prompt=prompt)
    assert before == (history, pending)
    assert all(x not in repr(result) for x in ("private", "visa_electron", "paymentservice", "拒卡", "secret"))
    return result


def _check(history, pending):
    result = _apply(history, pending)
    prompt = history[0]["content"]
    assert result and result.summary["state"] == "review_only"
    proposal = decision_qualification.preview(history, pending, prompt=prompt)
    assert holmes_io._same_json(trajectory.parse_report({"result": result.content}), proposal.report)
    assert result.summary["context"] == decision_context.inspect(history, pending, prompt=prompt)
    span = result.summary["span"]
    raw = pending["content"].encode("utf8")
    candidate = result.content.encode("utf8")
    i, old, new = span["start_byte"], span["removed_bytes"], span["inserted_bytes"]
    assert old > 0 and new > 0
    assert candidate[:i] == raw[:i] and candidate[i + new :] == raw[i + old :]
    assert candidate[:i] + raw[i : i + old] + candidate[i + new :] == raw
    assert raw[i : i + old].decode() and candidate[i : i + new].decode()
    assert not _apply(history, {**pending, "content": result.content})
    assert not hasattr(result, "message")
    assert "secret-reasoning" not in result.content
    return result


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("ascii_only", [True, False])
@pytest.mark.parametrize("frame", ["json", "compact", "uppercase", "bare"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_exact_unchanged_bytes_around_one_private_edit(card, ascii_only, frame, newline):
    history, report = _scenario(card)
    secondary = report["root_causes"][1]
    if card:
        secondary["explains"] = "解释 1 个 HTTP 500。对延迟贡献为 0。"
        kept = "解释 1 个 HTTP 500。"
    else:
        secondary["explains"] = (
            "仅说明 12:01:10 的 4 个 /cart 500（在用户 150 秒监控窗口之外）；对延迟贡献为 0%"
        )
        kept = "仅说明 12:01:10 的 4 个 /cart 500"
    decoy = {
        "object": "private",
        "private": [{"explains": secondary["explains"], "nested": ["}", True, None, 1000.0, -0.0]}],
    }
    report = {"not_causes": [decoy], **report}
    text = json.dumps(report, ensure_ascii=ascii_only, indent=2).replace("1000.0", "1.00e+3")
    text = text.replace('"root_causes"', r'"root_\u0063auses"').replace('"explains"', r'"expl\u0061ins"')
    text = text.replace("500", r"5\u0030\u0030").replace("/cart", r"\/cart")
    expected_prefix = (
        json.dumps(kept, ensure_ascii=ascii_only)[1:-1]
        .replace("500", r"5\u0030\u0030")
        .replace("/cart", r"\/cart")
    )
    if frame != "bare":
        label = "JSON" if frame == "uppercase" else "json"
        delimiter = "" if frame == "compact" else "\n"
        text = "前文 private 🧪 无影响\n" + TICKS + label + delimiter + text + delimiter + TICKS
    text = " \n\t" + text + "\t \n"
    pending = {
        "role": "assistant",
        "content": text.replace("\n", newline),
        "reasoning_content": "secret-reasoning",
        "provider_specific_fields": {"refusal": None},
    }
    result = _check(history, pending)
    assert result.content.count(expected_prefix) == 2
    assert "1.00e+3" in result.content and "-0.0" in result.content
    assert result.summary["context"]["has_preamble"] == (frame != "bare")
    assert result.content.count(newline) == pending["content"].count(newline)


@pytest.mark.parametrize(
    "old,new",
    [
        ("😀中文", "😀新"),
        ("copy\\path/", "copy\\path/\\"),
        ('a\t"first"b', 'a\t"other"b'),
        ("删除尾部", "删除"),
        ("共同末尾😀", "增加共同末尾😀"),
        ("\n前缀\t😀", "首项\t😀"),
        ("word", ""),
        ("", "word"),
    ],
)
@pytest.mark.parametrize("ascii_only", [True, False])
def test_offsets_do_not_split_simple_escapes_utf8_or_surrogate_pairs(old, new, ascii_only):
    original = {"root_causes": [{"object": "private", "explains": old}]}
    revised = deepcopy(original)
    revised["root_causes"][0]["explains"] = new
    text = json.dumps(original, ensure_ascii=ascii_only).replace("/", r"\/")
    result, span = decision_text._change(text, original, revised, 0)
    assert json.loads(result) == revised
    left, old_size, new_size = (span[k] for k in ("start_byte", "removed_bytes", "inserted_bytes"))
    assert text.encode()[:left] == result.encode()[:left]
    assert text.encode()[left + old_size :] == result.encode()[left + new_size :]
    assert text.encode()[left : left + old_size].decode() is not None


@pytest.mark.parametrize(
    "mode",
    [
        "duplicate",
        "inner_duplicate",
        "signature",
        "continuation",
        "partial",
        "preamble",
        "stale",
        "cyclic",
        "ambiguous",
        "bad_unicode",
    ],
)
def test_no_rewriting_of_untrusted_or_ambiguous_input(mode):
    history, report = _scenario(True)
    pending = _pending(report, True)
    if mode == "duplicate":
        pending["content"] = pending["content"].replace(
            '"root_causes":', r'"root_\u0063auses": [], "root_causes":'
        )
    if mode == "inner_duplicate":
        pending["content"] = pending["content"].replace('"explains":', r'"expl\u0061ins": "other", "explains":')
    if mode == "signature":
        pending["provider_specific_fields"] = {"signature": "private"}
    if mode == "continuation":
        pending["content"] += " 继续排查"
    if mode == "partial":
        pending["content"] = pending["content"][:-2]
    if mode == "preamble":
        pending["content"] = "以下仅供示例\n" + pending["content"]
    if mode == "stale":
        history[-1]["content"] = "private"
    if mode == "cyclic":
        pending["other"] = pending
    if mode == "ambiguous":
        pending["content"] += "\n" + pending["content"]
    if mode == "bad_unicode":
        pending["content"] = "private\ud800\n" + pending["content"]
    assert not decision_text.preview(history, pending, prompt=history[0]["content"])


@pytest.mark.parametrize("changed", ["preface", "arguments", "history"])
def test_mutation_while_checking_cannot_supply_new_text_or_a_different_history(monkeypatch, changed):
    history, report = _scenario(True)
    pending = _pending(report, True)
    original = decision_qualification.preview

    def during(*args, **kwargs):
        proposal = original(*args, **kwargs)
        assert proposal
        if changed == "preface":
            pending["content"] = "new\n" + pending["content"]
        if changed == "arguments":
            pending["tool_calls"] = [{}]
        if changed == "history":
            history[-1]["content"] = "different"
        return proposal

    monkeypatch.setattr(decision_qualification, "preview", during)
    assert not decision_text.preview(history, pending, prompt=history[0]["content"])
