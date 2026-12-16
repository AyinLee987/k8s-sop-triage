"""Run both command parsers in-process against a synthetic Boutique scenario."""

import json
import sys

import pytest
import test_log_assertion_cli as stubs

from scripts import holmes_pilot as pilot

stub_pilot, experiment, trial = stubs.stub_pilot, stubs.experiment, stubs.trial


@pytest.mark.parametrize("frame", ["none", "prod"])
@pytest.mark.parametrize(
    "bank,requested,version",
    [
        (2, "auto", "v2"),
        (4, "v2", "v2"),
        (3, "auto", "v3"),
        (4, "v3", "v3"),
        (4, "auto", "v4"),
        (3, "v4", "v4"),
    ],
)
def test_frame_only_changes_preface_and_bare_version(trial, bank, requested, version, frame):
    trial.scenarios[0]["bank"] = bank
    flags = ["--prompt", requested, "--frame", frame]
    assert trial.invoke(*flags) == trial.invoke(*flags) == 0
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    [child] = trial.pilots
    [ask] = trial.asks
    assert child[child.index("--frame") + 1] == frame
    assert child[child.index("--prompt") + 1] == requested
    artifact = json.loads((trial.out / "S01-r1.json").read_bytes())
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    plan = json.loads((trial.out / ".batch/plan.json").read_bytes())["plan"]

    advanced = version in ("v3", "v4")
    prefix = pilot.PROD_FRAME_V3 if advanced else pilot.PROD_FRAME
    description = pilot.remediate.describe(artifact["before"], checkout=advanced)
    bare = f"命名空间 test 里出了问题。用户反馈：slow\n监控看到的用户侧情况：{description}\n\n"
    bare += "请排查根因。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n"
    if advanced:
        bare += pilot.CHECK_STEPS + "\n\n"
    bare += {"v2": pilot.FORMAT, "v3": pilot.FORMAT_V3, "v4": pilot.FORMAT_V4}[version]
    expected = (prefix if frame == "prod" else "") + bare
    assert artifact["prompt"] == ask[ask.index("ask") + 1] == expected
    assert plan["prompt"] == requested and plan["frame"] == frame
    marked = advanced and frame == "none"
    if marked:
        assert plan["bare_prompt_versions_v1"] == {"S01": version}
    else:
        assert "bare_prompt_versions_v1" not in plan
    for record in (row, artifact):
        assert not record.get("error")
        assert record["frame"] == frame and record["prompt_version"] == version
        assert record["total_tokens"] == 17
        if marked:
            assert record["bare_prompt_version"] == version
        else:
            assert "bare_prompt_version" not in record


@pytest.mark.parametrize("history,block", [("messages", False), ("conversation_history", True)])
@pytest.mark.parametrize("change", ["match", "preface", "wrong_symptom", "same_line", "child_receipt"])
def test_pilot_verifies_actual_question_and_keeps_usage(trial, monkeypatch, tmp_path, history, block, change):
    out = tmp_path / "attempt.json"

    def ask(cmd, env, path):
        prompt = cmd[cmd.index("ask") + 1]
        text = prompt
        if change == "preface":
            text = pilot.PROD_FRAME_V3 + prompt
        elif change == "wrong_symptom":
            text = prompt.replace("slow", "different")
        elif change == "same_line":
            text += " changed"
        text += "\n\nExtra Holmes instructions"
        content = [{"type": "text", "text": text}] if block else text
        data = {
            "result": "synthetic",
            "total_tokens": 17,
            "num_llm_calls": 1,
            history: [
                {"role": "system", "content": "synthetic system"},
                {"role": "user", "content": content},
                {"role": "assistant", "content": "synthetic"},
            ],
        }
        if change == "child_receipt":
            data["bare_prompt_version"] = "v4"
        return data

    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", "--frame", "none", "--out", str(out)])
    status = pilot.main()
    saved = json.loads(out.read_bytes())
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    assert saved["total_tokens"] == 17 and saved["num_llm_calls"] == 1
    if change == "match":
        assert status == 0 and not saved.get("error")
        assert saved["bare_prompt_version"] == "v4"
    else:
        assert status == 1 and saved["error"] == "unexpected_prompt_frame"
