"""Agreement across terminal, stream, and host boundaries for a pending answer."""

import json

import pytest
from test_decision_correction import _walk
from test_decision_scope import _scenario
from test_decision_stream import _run
from test_dispatch_review_cli import _invoke, _json

from triage import decision_review, decision_scope


def _input(card):
    history, report = _scenario(card)
    return [*history, {"role": "assistant", "content": json.dumps(report, ensure_ascii=False)}]


@pytest.mark.parametrize("card", [True, False])
def test_unchanged_input_and_identical_review_from_all_readers(tmp_path, card):
    data = _input(card)
    expected = decision_scope.review(data[:-1], data[-1])
    direct = decision_review.review(data)
    assert direct["symptom_check"] == expected and direct["state"] == "answer"
    assert _json(tmp_path, data, "--answer-scope") == {
        "mode": "answer_scope",
        "version": 1,
        "runs": 1,
        "readable": 1,
        "supported": 1,
        "reviews": [expected],
    }
    plain = _invoke(tmp_path, data, "--answer-scope", "--turn", "2").stdout.decode().replace("\r\n", "\n")
    assert decision_scope.markdown(expected).strip() in plain
    assert "不能相加" in plain and "第 2 项" in plain and "visa_electron" not in plain
    raw = json.dumps(data, ensure_ascii=False).encode() + b"\n"
    assert _run(raw, limit=len(raw)) == [direct]
    guard, actions = _walk(data, None)
    assert guard.latest == direct and actions == [False, False]


@pytest.mark.parametrize("card", [True, False])
def test_no_hint_reuse_for_another_investigation_or_next_tool_decision(card):
    full = _input(card)
    other = [{"role": "assistant", "content": "hello"}]
    prefixes = [full[:-2], full, other, full[:-2]]
    payload = b"".join(json.dumps(data).encode() + b"\n" for data in prefixes)
    notes = _run(payload, limit=len(payload))
    assert ["symptom_check" in n for n in notes] == [False, True, False, False]
    assert notes[0] == notes[-1] and notes[0]["state"] == "tools"


@pytest.mark.parametrize("mode", ["unreadable", "multiple", "unknown", "no_claim", "cache"])
def test_show_abstentions_separately(tmp_path, mode):
    data = _input(True)
    value = data[-1]["content"]
    if mode == "unreadable":
        data[-1]["content"] = "free text"
    if mode == "multiple":
        data[-1]["content"] = (
            "\x60\x60\x60json\n{}\n\x60\x60\x60\n\x60\x60\x60json\n" + value + "\n\x60\x60\x60"
        )
    if mode == "unknown":
        data[-1]["provider_specific_fields"] = {"refusal": "no"}
    if mode == "no_claim":
        data[-1]["content"] = value.replace("贡献为 0", "贡献为 1")
    if mode == "cache":
        data[-1]["token_count"] = 150
    result = _json(tmp_path, data, "--answer-scope")
    assert result["readable"] == int(mode != "unreadable")
    assert result["supported"] == int(mode in ("no_claim", "cache"))
    assert len(result["reviews"]) == int(mode == "cache")


@pytest.mark.parametrize(
    "args",
    [
        ("--turn", "1"),
        ("--turn", "3"),
        ("--cart-claim",),
        ("--cart-check", "x"),
        ("--compare-replies",),
        ("--static-checks",),
        ("--jsonl",),
    ],
)
def test_cli_rejects_mixed_modes_and_tool_turns(tmp_path, args):
    proc = _invoke(tmp_path, _input(False), "--answer-scope", *args)
    assert proc.returncode == 2 and not proc.stdout
