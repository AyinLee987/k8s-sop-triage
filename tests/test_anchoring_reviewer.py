"""Synthetic reviewer responses, with no model client, credentials or cluster."""

import json
import sys
from types import SimpleNamespace

import pytest
import test_pilot_failures

from scripts import anchoring_pilot as anchor

offline_lab = test_pilot_failures.lab
ASK = anchor.ask_reviewer
FENCE = chr(96) * 3
ACCEPT = '{"verdict":"accept"}'
PRIVATE = "synthetic-provider-detail"
ERROR = json.dumps({"error": PRIVATE})


def reply(text, tokens=7, reason="stop"):
    message = SimpleNamespace(content=text)
    choice = SimpleNamespace(message=message, finish_reason=reason)
    return SimpleNamespace(choices=[choice], usage=SimpleNamespace(total_tokens=tokens))


def simulate(lab, monkeypatch, *responses):
    requests = []
    queue = iter(responses)

    def create(**kwargs):
        requests.append(kwargs["messages"][0]["content"])
        return next(queue)

    def client(**options):
        assert options["max_retries"] == 0
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=client))
    monkeypatch.setattr(anchor, "ask_reviewer", ASK)
    lab.replies.append((test_pilot_failures.ANSWER, 0))
    code = lab.invoke("m5", ids="one")
    assert lab.injected == lab.resets == ["one"] and len(lab.calls) == 1
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    artifact = json.loads((lab.anchor / "one-m5-r1.json").read_bytes())
    return code, requests, row, artifact


def assert_stopped(run, requests, known):
    code, sent, row, artifact = run
    assert code == 1 and sent == requests
    assert row["stages"][-1]["tokens"] == known
    assert row["stages"][-1]["verdict"] == "error"
    assert (
        row["total_tokens"] == artifact["total_tokens"] == test_pilot_failures.ANSWER["total_tokens"] + known
    )
    assert row["usage_incomplete"] and artifact["usage_incomplete"]
    assert row["error"] == artifact["error"] == "review_failed"
    assert "result" not in artifact and PRIVATE not in json.dumps([row, artifact])


@pytest.mark.parametrize("tokens", [None, -1, False, "4", 4.5, 2**63])
@pytest.mark.parametrize("reason", ["length", "stop"])
def test_invalid_usage_blocks_retry_and_senior(offline_lab, monkeypatch, tokens, reason):
    run = simulate(offline_lab, monkeypatch, reply("partial", tokens, reason), reply(ACCEPT))
    assert_stopped(run, [anchor.DEVIL], 0)


def test_missing_usage_on_retry_preserves_both_prior_bills(offline_lab, monkeypatch):
    last = reply(ACCEPT)
    del last.usage
    run = simulate(offline_lab, monkeypatch, reply("question", 11), reply("partial", 13, "length"), last)
    assert_stopped(run, [anchor.DEVIL, anchor.SENIOR, anchor.SENIOR], 24)


@pytest.mark.parametrize("reason", ["length", "stop"])
@pytest.mark.parametrize("level", ["response", "choice", "message"])
def test_explicit_provider_error_is_terminal_even_on_length(offline_lab, monkeypatch, reason, level):
    first = reply("text", 9, reason)
    choice = first.choices[0]
    part = {"response": first, "choice": choice, "message": choice.message}[level]
    part.error = {}
    run = simulate(offline_lab, monkeypatch, first, reply(ACCEPT))
    assert_stopped(run, [anchor.DEVIL], 9)


@pytest.mark.parametrize(
    "bad",
    [reply(ERROR, 9, "length"), reply("\ud800", 9), reply("text", 9, "content_filter")],
)
def test_unusable_response_cannot_trigger_another_call(offline_lab, monkeypatch, bad):
    run = simulate(offline_lab, monkeypatch, bad, reply(ACCEPT))
    assert_stopped(run, [anchor.DEVIL], 9)


def test_disagreement_on_senior_completion_stops_reinvestigation(offline_lab, monkeypatch):
    last = reply('{"verdict":"reinvestigate"}', 9)
    last.finish_reason = "length"
    run = simulate(offline_lab, monkeypatch, reply("critique", 7), last)
    assert_stopped(run, [anchor.DEVIL, anchor.SENIOR], 16)


@pytest.mark.parametrize(
    "text",
    [
        ERROR,
        f"{FENCE}json\n{ERROR}\n{FENCE}",
        f"{FENCE}\n{ERROR}\n{FENCE}",
        '{"finish_reason":"length"}',
        '{"error":true,"error":null}',
    ],
)
def test_standalone_error_is_not_a_critique_and_cannot_resume(offline_lab, monkeypatch, text):
    run = simulate(offline_lab, monkeypatch, reply(text, 13), reply(ACCEPT))
    assert_stopped(run, [anchor.DEVIL], 13)
    answer = test_pilot_failures.ANSWER["result"]
    old = {
        "result": answer,
        "first_result": answer,
        "review": {"devil": text, "senior": ACCEPT, "verdict": "accept"},
    }
    monkeypatch.setattr(anchor.holmes_io, "read_response", lambda path: old)
    assert not anchor._complete_output(None, "m5")


@pytest.mark.parametrize(
    "critique",
    [
        f"请核对这条失败日志的时间。\n{FENCE}json\n{ERROR}\n{FENCE}",
        ERROR + " 有可能来自另一次调用，请核对它是否早于 " + '{"status":200}',
        '{"error":false,"examples":[{"error":"failed"}]}',
    ],
)
def test_quoted_error_does_not_block_a_valid_review_or_bounded_retry(offline_lab, monkeypatch, critique):
    code, sent, row, artifact = simulate(
        offline_lab, monkeypatch, reply(None, 7, "length"), reply(critique, 11), reply(ACCEPT, 13)
    )
    assert code == 0 and sent == [anchor.DEVIL, anchor.DEVIL, anchor.SENIOR]
    assert row["stages"][-1]["tokens"] == 31 and not row.get("usage_incomplete")
    assert artifact["review"]["devil"] == critique
    assert anchor._complete_output(offline_lab.anchor / "one-m5-r1.json", "m5")


@pytest.mark.parametrize("arm", ["re", "m5"])
@pytest.mark.parametrize("counts", [{}, {"total_tokens": None}, {"total_tokens": 21, "usage_incomplete": True}])
def test_missing_first_bill_never_triggers_another_spend(offline_lab, arm, counts):
    lab = offline_lab
    lab.replies.append(({"result": test_pilot_failures.ANSWER["result"], **counts}, 0))
    assert lab.invoke(arm, ids="one") == 1
    assert not lab.reviewers and len(lab.calls) == 1
    first = json.loads((lab.anchor / f"one-{arm}-r1-a1.json").read_bytes())
    result = json.loads((lab.anchor / f"one-{arm}-r1.json").read_bytes())
    assert first["result"] and first["usage_incomplete"]
    assert result["error"] == "missing_usage" and result["usage_incomplete"]
    assert result["total_tokens"] == (counts.get("total_tokens") or 0)


def test_unknown_last_bill_marks_subtotal_without_retrying_or_discarding_answer(offline_lab):
    lab = offline_lab
    last = {"result": test_pilot_failures.ANSWER["result"]}
    lab.replies.extend([(test_pilot_failures.ANSWER, 0), (last, 0)])
    assert lab.invoke("re", ids="one") == 0
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    result = json.loads((lab.anchor / "one-re-r1.json").read_bytes())
    assert result["result"] == last["result"]
    assert result["usage_incomplete"] and row["usage_incomplete"]
    assert result["total_tokens"] == row["total_tokens"] == test_pilot_failures.ANSWER["total_tokens"]
    assert lab.invoke("re", ids="one") == 0 and len(lab.calls) == 2
