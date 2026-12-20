"""Test the local adapter without fetching upstream code or trajectories."""

import json
import zipfile

import pytest

from scripts import agentdebugx_baseline as baseline


def sample():
    return {
        "mistake_step": "0",
        "mistake_agent": "withheld",
        "mistake_reason": "withheld",
        "question": "Where?",
        "ground_truth": "Paris",
        "history": [
            {"role": "human", "content": "question", "extra": "withheld"},
            {"name": "A", "role": "assistant", "content": "report"},
        ],
    }


def test_adapter_uses_only_public_fields():
    clean = sample()
    task = baseline.adapter(clean, "case")
    assert task["goal"] == "Where?" and task["metadata"] == {"ground_truth": "Paris"}
    assert "withheld" not in json.dumps(task)
    assert [(e["agent_name"], e["step_index"], e["output"]) for e in task["events"]] == [
        ("human", 0, "question"),
        ("A", 1, "report"),
    ]
    clean.update(mistake_agent="new", mistake_step="1", mistake_reason="new")
    assert baseline.adapter(clean, "case") == task


@pytest.mark.parametrize("step", ["0", "1", "2", "-1"])
def test_full_history_bounds_and_separate_gold(monkeypatch, step):
    monkeypatch.setattr(baseline, "GROUPS", {"Fake": 1})
    files = {"Who&When/Fake/1.json": json.dumps({**sample(), "mistake_step": step})}
    if step not in ("0", "1"):
        with pytest.raises(ValueError):
            baseline.observations(files)
        return
    tasks, gold = baseline.observations(files)
    assert list(tasks) == list(gold) == ["Fake/1"]
    assert gold["Fake/1"] == {"mistake_step": int(step), "mistake_agent": "withheld"}
    assert "withheld" not in json.dumps(tasks)


@pytest.mark.parametrize("source", [False, True])
def test_only_the_pinned_trees_are_accepted(tmp_path, source):
    archive = tmp_path / "fake.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("name/src/agentdebug/init.py", b"unexpected")
        stream.writestr("name/Who&When/fake.json", b"{}")
    with pytest.raises(ValueError, match="unexpected public tree"):
        baseline.pinned(archive, source)


def test_mapping_of_published_metrics():
    assert [round(hit * 100 / 184, 1) for hit in baseline.PUBLISHED] == [14.1, 1.6, 6.5, 1.6, 2.7]
