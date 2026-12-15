"""Only local doubles for the two CLI entry points. No scenarios or configuration are loaded."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_observation_regression import complete, observe

from scripts import anchoring_pilot as anchor

loop = anchor.holmes_loop
ACTION = json.dumps({"actions": [{"op": "restart", "deployment": "frontend"}]})
ANSWER = {"result": "analysis\n```json\n{\"root_causes\": []}\n```", "total_tokens": 30, "tool_calls": []}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    scenarios = [{"id": x, "app": "boutique", "pool": "learn", "symptom": "example"} for x in ("one", "two")]
    calls, injected, resets, reviewers, replies = [], [], [], [], []
    rows = [complete(f"page-{i}", ms=300 if i < 8 else 2, path="/") for i in range(38)]
    rows.extend([complete("a", ms=2), complete("b", ms=2)])
    obs = observe(rows, rows, rows, rows)

    def noop(*args, **kwargs):
        pass

    lc = SimpleNamespace(ns="sandbox", confirm_since="start", verify_healthy=noop, confirm=noop,
                         inject=lambda sc, log: injected.append(sc["id"]), reset=lambda sc, log: resets.append(sc["id"]),
                         _run=lambda *args: SimpleNamespace(ok=True, stdout=""))
    for module in (loop, anchor):
        monkeypatch.setattr(module, "REPO", tmp_path)
        monkeypatch.setattr(module, "cfg", lambda name, default=None: default or "example")
        monkeypatch.setattr(module, "path_cfg", noop)
        monkeypatch.setattr(module, "load_dotenv", noop)
        monkeypatch.setattr(module, "KubectlRunner", lambda **kw: object())
        monkeypatch.setattr(module, "load_scenarios", lambda **kw: scenarios)
        monkeypatch.setattr(module, "make_lifecycle", lambda *args: lc)
    monkeypatch.setattr(loop, "holmes_env", lambda skills: {})
    monkeypatch.setattr(loop.remediate, "observe", lambda *args, **kw: obs)
    monkeypatch.setattr(loop.remediate, "recover", lambda lc: [])
    monkeypatch.setattr(loop.remediate, "restore_baseline", lambda lc: [])
    monkeypatch.setattr(loop, "verify_actions", lambda *args: pytest.fail("failed response authorized a write"))

    def fake_holmes(cmd, **kw):
        path = Path(cmd[cmd.index("--json-output-file") + 1])
        assert not path.exists()
        calls.append(path)
        if not replies:
            pytest.fail("unexpected model call")
        body, code = replies.pop(0)
        if body is not None:
            path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
        if isinstance(code, BaseException):
            raise code
        return SimpleNamespace(returncode=code, stderr="private-provider-detail", stdout="")

    def no_review(*args):
        reviewers.append(args)
        pytest.fail("invalid request triggered paid review")

    monkeypatch.setattr(subprocess, "run", fake_holmes)
    monkeypatch.setattr(anchor, "ask_reviewer", no_review)

    def invoke(mode, *args, ids="one,two"):
        target = loop if mode == "loop" else anchor
        cli = [ids] if target is loop else ["--scenarios", ids, "--arms", mode]
        monkeypatch.setattr(sys, "argv", ["fake", "--tag", "test", *cli, *args])
        return target.main()

    return SimpleNamespace(invoke=invoke, replies=replies, injected=injected, resets=resets, calls=calls, reviewers=reviewers,
                           lc=lc, anchor=tmp_path / "results/anchoring/test", loop=tmp_path / "results/holmes_loop/test")


@pytest.mark.parametrize("mode", ["loop", "m5", "re", "base"])
@pytest.mark.parametrize(("body", "code", "reason"), [
    ({"result": ACTION, "total_tokens": 17}, 7, "holmes_exit"),
    ({"result": ACTION, "error": "private-provider-detail"}, 0, "holmes_error"),
    ({"result": ACTION, "error": 0}, 0, "holmes_error"),
    ({"result": ACTION, "error": {}}, 0, "holmes_error"),
    ({"result": ACTION, "error": []}, 0, "holmes_error"),
    ({"result": ACTION, "finish_reason": "length"}, 0, "incomplete_answer"),
    ({"result": ACTION, "tool_calls": [1]}, 0, "invalid_calls"),
    ({"result": ACTION, "metadata": {"finish_reason": "length"}}, 0, "incomplete_answer"),
    ({"result": ACTION, "messages": [{"role": "assistant", "content": '{"actions":[]}'}]}, 0, "answer_mismatch"),
    ({"result": ACTION, "messages": [{"role": "assistant", "content": ACTION, "finish_reason": "length"}]}, 0, "incomplete_answer"),
    ({"result": ACTION, "conversation_history": [{"role": "assistant", "content": ACTION, "tool_calls": [{}]}]}, 0, "incomplete_answer"),
    ({"result": ACTION, "total_tokens": -1}, 0, "invalid_usage"),
    ('{"result":"old","result":' + json.dumps(ACTION) + "}", 0, "invalid_output"),
    ({"result": "  "}, 0, "missing_answer"),
    (None, 0, "invalid_output"),
    ({"result": ACTION}, subprocess.TimeoutExpired("private-provider-detail", 1500), "holmes_timeout"),
])
def test_failed_call_stops_before_further_work_or_another_scenario(lab, mode, body, code, reason):
    lab.replies.append((body, code))
    assert lab.invoke(mode) == 1
    assert lab.injected == lab.resets == ["one"]
    assert len(lab.calls) == 1 and not lab.reviewers
    if mode == "loop":
        record = json.loads((lab.loop / "one.json").read_text(encoding="utf-8"))
        assert record["outcome"] == "agent_error"
        row, = record["rounds"]
        assert row["error"] == reason and row["plan"] is None and row["actions"] == []
    else:
        record = json.loads((lab.anchor / "runs.jsonl").read_text(encoding="utf-8"))
        assert record["error"] == reason and record["root_causes"] is None
        answer = json.loads((lab.anchor / f"one-{mode}-r1.json").read_text(encoding="utf-8"))
        assert answer["error"] == reason and "result" not in answer
    assert record["usage_incomplete"] and "private-provider-detail" not in json.dumps(record)
    if code == 7:
        assert record["total_tokens"] == 17


def test_loop_archives_previous_record_and_cannot_read_its_answer(lab):
    lab.loop.mkdir(parents=True)
    for name in ("one.json", "one-round1.json", "one-round4.json"):
        (lab.loop / name).write_text(json.dumps({"result": ACTION}), encoding="utf-8")
    lab.replies.append((None, 0))
    assert lab.invoke("loop") == 1
    archive, = lab.loop.glob("previous-one-*")
    assert len(list(archive.iterdir())) == 3
    assert json.loads((archive / "one-round1.json").read_bytes())["result"] == ACTION
    assert not (lab.loop / "one-round4.json").exists()
    assert json.loads((lab.loop / "one-round1.json").read_bytes())["error"] == "invalid_output"


def test_cleanup_failure_has_priority(lab):
    def fail(*args):
        raise OSError("reset failed")

    lab.lc.reset = fail
    lab.replies.append((None, 1))
    assert lab.invoke("loop") == 2 and len(lab.calls) == 1


@pytest.mark.parametrize("tail", ["", "-a1", "-a2"])
def test_preflight_checks_even_a_later_stale_anchoring_stage_before_starting(lab, tail):
    lab.anchor.mkdir(parents=True)
    old = lab.anchor / f"two-m5-r1{tail}.json"
    old.write_text("old")
    with pytest.raises(SystemExit, match="existing anchoring output"):
        lab.invoke("m5")
    assert not lab.calls and not lab.injected and old.read_text() == "old"


def test_interrupted_anchor_cannot_be_silently_repeated(lab):
    lab.replies.append((None, KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        lab.invoke("re")
    assert (lab.anchor / "pending.json").exists()
    with pytest.raises(SystemExit, match="interrupted"):
        lab.invoke("re")
    assert len(lab.calls) == 1 and lab.resets == ["one"]


def test_anchor_failure_second_stage_keeps_usage_without_publishing_the_first_as_final(lab):
    lab.replies.extend([(ANSWER, 0), (dict(ANSWER, total_tokens=12), 1)])
    assert lab.invoke("re") == 1
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    assert row["total_tokens"] == 42 and row["root_causes"] is None
    assert "result" not in json.loads((lab.anchor / "one-re-r1.json").read_bytes())
    with pytest.raises(SystemExit, match="failed"):
        lab.invoke("re")
    assert len(lab.calls) == 2


def test_success_can_resume_without_spending_but_changed_answer_or_settings_block_it(lab):
    lab.replies.append((ANSWER, 0))
    assert lab.invoke("base", ids="one") == 0
    assert lab.invoke("base", ids="one") == 0
    with pytest.raises(SystemExit, match="incompatible"):
        lab.invoke("base", "--max-steps", "12", ids="one")
    (lab.anchor / "one-base-r1.json").write_text(json.dumps(dict(ANSWER, total_tokens=90)))
    with pytest.raises(SystemExit, match="incompatible"):
        lab.invoke("base", ids="one")
    assert len(lab.calls) == 1


def test_failed_review_keeps_charged_first_review_and_never_reinvestigates(lab, monkeypatch):
    lab.replies.append((ANSWER, 0))
    reviewers = iter([("first", 15), anchor.ReviewFailure("private-provider-detail", 11)])

    def review(*args):
        response = next(reviewers)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(anchor, "ask_reviewer", review)
    assert lab.invoke("m5") == 1
    record = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    assert record["total_tokens"] == 56 and record["error"] == "review_failed"
    assert "private-provider-detail" not in json.dumps(record) and len(lab.calls) == 1


@pytest.mark.parametrize("verdict", ["accept", "reinvestigate"])
def test_successful_reviews_use_the_same_number_of_calls(lab, monkeypatch, verdict):
    lab.replies.extend([(ANSWER, 0), (ANSWER, 0)])
    reviewers = iter([("first", 15), ('```json\n{"verdict":"' + verdict + '"}\n```', 11)])
    monkeypatch.setattr(anchor, "ask_reviewer", lambda *args: next(reviewers))
    assert lab.invoke("m5", ids="one") == 0
    assert len(lab.calls) == (1 if verdict == "accept" else 2)
    assert json.loads((lab.anchor / "one-m5-r1.json").read_bytes())["review"]["verdict"] == verdict


@pytest.mark.parametrize("review", [
    "missing decision", '{"verdict":"unknown"}', '{"verdict":"accept","verdict":"reinvestigate"}',
    '```json\n{"verdict":"accept"}\n```\n```json\n{"verdict":',
])
def test_an_ambiguous_review_cannot_authorize_another_paid_call(lab, monkeypatch, review):
    lab.replies.append((ANSWER, 0))
    reviewers = iter([("first", 15), (review, 11)])
    monkeypatch.setattr(anchor, "ask_reviewer", lambda *args: next(reviewers))
    assert lab.invoke("m5") == 1 and len(lab.calls) == 1
    record = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    assert record["error"] == "review_failed" and record["total_tokens"] == 56


def test_reviewer_keeps_bounded_truncation_retry_but_does_not_repeat_transport_failure(monkeypatch):
    replies = iter([("partial", "length"), ("complete", "stop"), ("", "length"), TimeoutError("private")])

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            self.chat = SimpleNamespace(completions=self)

        def create(self, **kwargs):
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            text, reason = reply
            choice = SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=reason)
            return SimpleNamespace(usage=SimpleNamespace(total_tokens=12), choices=[choice])

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=Client))
    monkeypatch.setattr(anchor, "cfg", lambda key, default=None: default or "unused")
    assert anchor.ask_reviewer("test", "user", "fake") == ("complete", 24)
    with pytest.raises(anchor.ReviewFailure) as failed:
        anchor.ask_reviewer("test", "user", "fake")
    assert str(failed.value) == "review_failed" and failed.value.tokens == 12


def test_successful_loop_reuse_preserves_the_older_run_together(lab):
    for tokens in (3, 12):
        lab.replies.append(({"result": '{"actions":[]}', "total_tokens": tokens}, 0))
        assert lab.invoke("loop", ids="one") == 0
    archive, = lab.loop.glob("previous-one-*")
    for folder, expected in ((archive, 3), (lab.loop, 12)):
        assert json.loads((folder / "one.json").read_bytes())["total_tokens"] == expected
        assert json.loads((folder / "one-round1.json").read_bytes())["total_tokens"] == expected


@pytest.mark.parametrize("extra", [{}, {"resolved": None}, {"resolved": 0}, {"resolved": "false"}])
def test_ambiguous_initial_recovery_state_stops_before_paid_call(lab, monkeypatch, extra):
    monkeypatch.setattr(loop.remediate, "observe", lambda *args, **kw: {"requests": 40, **extra})
    assert lab.invoke("loop") == 3
    assert not lab.calls and not lab.reviewers
    assert lab.injected == lab.resets == ["one"]
    result = json.loads((lab.loop / "one.json").read_bytes())
    assert result["outcome"] == "verification_error" and result["rounds"] == []
