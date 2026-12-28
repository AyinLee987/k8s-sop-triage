"""Contract tests for the ablation. Synthetic sessions only."""

import json
from unittest.mock import patch

import pytest

from scripts import harness_ablation as study
from scripts import harness_session as session
from scripts.harness_ablation_audit import access_stats
from triage.harness_reader import receipt


def test_permutation_blocks():
    jobs = study.plan()
    study.validate_plan(jobs)
    assert {x["case"] for x in jobs[:4]} == {"FL04-r2"}
    assert {x["rep"] for x in jobs[:12]} == {1}
    jobs[0]["arm"] = jobs[1]["arm"]
    with pytest.raises(ValueError):
        study.validate_plan(jobs)


def test_remove_untrusted_directions():
    for proposal in (
        "删除第二项",
        "移出第二项",
        "改用第三份回包",
        "保留全部根因",
        "只查一次",
        "提到frontend",
        "direct 42",
    ):
        assert study.visible(proposal) == ("", True)
    assert study.visible("核查与告警的联系") == ("核查与告警的联系", False)


def entry():
    return {
        "mode": "experience",
        "source": "general",
        "cue": "cross-check impact",
        "patch": "check a counterexample",
        "rejected": [],
        "evidence": "never include the reference output",
    }


def test_library_is_optional_and_opaque():
    data = entry()
    assert study.resource(data, False) == ([], ["empty"])
    index, pages = study.resource(data, True)
    assert data["patch"] not in str(index)
    assert data["evidence"] not in str(pages)
    assert json.loads(pages[0])["patch"] == data["patch"]
    for bad in ({**data, "mode": "one_off"}, {**data, "rejected": ["unstable"]}):
        with pytest.raises(ValueError):
            study.resource(bad, True)


def test_library_budget_is_one_and_nonreader_can_finish(tmp_path):
    session.put(tmp_path / "library.json", {"read_limit": 1})
    messages = "\n".join(
        [
            session.encode(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "{}"},
                }
            ),
            session.encode({"type": "turn.completed", "usage": {}}),
        ]
    )
    assert session.decode(messages, tmp_path, True, library=True)["reads"] == []
    with pytest.raises(ValueError):
        session.decode(messages, tmp_path, True)
    params = {"name": "receipt", "arguments": {"issued": 1}}
    assert not receipt(tmp_path, ["prior"], params)["isError"]
    assert receipt(tmp_path, ["prior"], params)["isError"]


def test_no_model_rerun_on_recovered_completion(tmp_path):
    shape = session.schema(code="integer")
    model = session.EDITOR
    msg = "test"
    session.put(
        tmp_path / "input.json",
        {
            "model": model,
            "prompt": msg,
            "input_hash": session.digest([model, msg, shape, None]),
        },
    )
    session.put(tmp_path / "completed.json", {"elapsed": 0.2})
    session.put(tmp_path / "schema.json", shape)
    (tmp_path / "events.jsonl").write_text(
        "\n".join(
            [
                session.encode(
                    {
                        "type": "item.completed",
                        "item": {"type": "agent_message", "text": '{"code":1}'},
                    }
                ),
                session.encode({"type": "turn.completed", "usage": {}}),
            ]
        ),
        encoding="utf-8",
    )
    with patch.object(
        session.subprocess, "run", side_effect=AssertionError("no retries")
    ):
        with pytest.raises(ValueError):
            session.call(tmp_path, "changed", shape)
        assert session.call(tmp_path, msg, shape)["result"] == {"code": 1}
        assert session.call(tmp_path, msg, shape)["seconds"] == 0.2


@pytest.mark.parametrize("arm", study.VARIANTS)
def test_single_cell_blinds_order_and_adds_equal_budget_choice(tmp_path, arm):
    editor_calls = {}
    solver_calls = {}
    ref = {"reads": [{"issued": 1}], "result": {"move": 0}}

    def edit(folder, prompt, shape, pages, *, library):
        name = folder.name
        editor_calls[name] = prompt
        assert library and (pages == ["empty"]) == arm.startswith("empty")
        if name.startswith("edit"):
            out = {
                "patch": "generic proposal" if name == "edit0" else "second proposal"
            }
        else:
            assert study.ROLES["domain"] not in prompt
            assert '"A":{"instruction":"second proposal"' in prompt
            out = {"choice": "A", "patch": ""}
        return {"reads": [], "result": {**out, "use": "skip", "why": "reason"}}

    def actor(folder, sample, patch, *, mark_invalid):
        assert mark_invalid
        solver_calls[folder.name] = patch
        return ref

    job = {"arm": arm, "swap": True, "case": "test", "rep": 1}
    with (
        patch.object(study, "call", side_effect=edit),
        patch.object(study, "run_probe", side_effect=actor),
    ):
        out = study.one_arm(tmp_path, job, ({}, []), ref, entry())
    assert len(editor_calls) == len(solver_calls) == (4 if arm == "lib_split" else 3)
    assert solver_calls["final"] == "second proposal"
    assert (editor_calls["edit0"] == editor_calls["edit1"]) == arm.endswith("generic")
    if arm == "lib_split":
        assert solver_calls["rerun"] == solver_calls["final"]
        assert out["picked"]["move"] == 0
    assert (
        access_stats([out])["access"]["enabled" if arm.startswith("lib") else "empty"][
            "n"
        ]
        == 3
    )
