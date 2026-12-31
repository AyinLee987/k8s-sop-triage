from copy import deepcopy

import pytest

from scripts import enum_result as z


def example():
    truth = {
        "q002": {"service": "a"},
        "q001": {"service": "b"},
        "q007": {"service": "b"},
    }
    first = {
        "q002": {"service": "a"},
        "q001": {"service": "c"},
        "q007": {"service": "b"},
    }

    def answer(name, dispatch, values):
        return {
            "service": name,
            "dispatch": dispatch,
            "votes": values,
            "order": True,
            "claim": None,
            "mention": False,
        }

    template = {k: answer("a", "send", ["", ""]) for k in z.e.ORIGINS}
    rows = {k: deepcopy(template) for k in truth}
    rows["q002"]["A1"] = answer("b", "hold", ["a", "a"])
    rows["q002"]["A2"] = answer("b", "send", ["a", "a"])
    rows["q001"]["B1"] = answer("b", "hold", ["a", "a"])
    rows["q001"]["B2"] = None
    rows["q007"]["B2"] = answer(None, "send", ["a", "a"])
    return rows, truth, first, z.analysis.score(rows, truth)


def test_distinguish_wrong_preference_from_wrong_service():
    details = z.explain(*example())
    assert details["A1"]["q002"] == {
        "conflict": True,
        "send": False,
        "initial_hit": True,
        "field_hit": False,
        "preference_hit": True,
        "changed": True,
        "rule": False,
    }
    assert details["A2"]["q002"]["send"]
    assert details["B1"]["q001"]["conflict"]
    assert not details["B1"]["q001"]["preference_hit"]
    assert details["B1"]["q001"]["field_hit"]
    assert not details["A1"]["q001"]["conflict"]
    assert details["B2"] == {}


def test_count_only_complete_pairs_for_repeatability():
    rows, truth, _, score = example()
    a, b = z.stability(rows, truth, score).values()
    assert a["both_valid"] == 3 and a["same_choice"] == 3
    assert a["both_conflict"] == ["q002"]
    assert a["repeated_wrong_send"] == ["q001", "q007"]
    assert b["both_valid"] == b["both_hit"] == 1
    assert b["both_conflict"] == [] and b["either_conflict"] == ["q001"]


def test_reject_aggregation_mismatch():
    rows, truth, first, score = example()
    score["all"]["sources"]["A1"]["conflict_cases"] = []
    with pytest.raises(ValueError):
        z.explain(rows, truth, first, score)


def elapsed():
    return {
        "part": {
            "records": {
                "001": {"usage": [120, 5, 90], "issue": ""},
                "002": {"usage": None, "issue": "exit"},
            },
            "jobs": {"001": ["q1", "A1"], "002": ["q1", "B1"]},
        },
        "seconds": {"001": 2, "002": 5},
    }


def test_usage_and_times():
    x = elapsed()
    assert z.effort(x, "A1") == {
        "recorded": 1,
        "calls": 1,
        "issues": {},
        "tokens": [120, 5, 90],
        "median": 2,
        "p95": 2,
    }
    assert z.effort(x, "B1")["issues"] == {"exit": 1}
    assert z.effort(x)["median"] == 3.5 and z.effort(x)["p95"] == 5
    x["seconds"]["001"] = -1
    with pytest.raises(ValueError):
        z.effort(x)
    x["seconds"].pop("001")
    with pytest.raises(ValueError):
        z.effort(x)


def test_common_choice_comparison_excludes_silent_peers():
    rows, truth, _, _ = example()
    rows["q002"]["B1"]["votes"] = ["a", "a"]
    report = z.analysis.score(rows, truth)
    x = z.shared_comparisons(rows, report["all"]["sources"])
    assert x["1"]["both"] == 1 and x["1"]["neither"] == 1
    assert x["1"]["A"]["conflict_matched"] == ["q002"]
    assert x["1"]["B"]["conflict_unmatched"] == ["q001"]
    assert x["2"]["both"] == 0 and x["2"]["A"]["only"] == 1
    assert x["2"]["B"]["only"] == 0


def test_two_batches_of_nine_replay_as_distinct_keys(tmp_path, monkeypatch):
    # Exercise real on-disk playback and the variable-length job keys without model calls.
    votes = {f"k{i}": "abc" for i in range(1, 10)}

    def simulate(folder, args, cmd):
        folder.mkdir()
        for name, value in args.items():
            z.h.put(folder / (name + ".json"), value)
        events = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": z.h.encode(votes)},
            },
            {
                "type": "turn.completed",
                "usage": {"input_tokens": 12, "output_tokens": 2},
            },
        ]
        (folder / "events.jsonl").write_text(
            "\n".join(map(z.h.encode, events)), encoding="utf8"
        )
        z.h.put(
            folder / "exit.json", {"status": 0, "elapsed": 0.8, "args": z.h.digest(cmd)}
        )

    monkeypatch.setattr(z.e.engine.cli, "_run", simulate)
    monkeypatch.setattr(z.e.subprocess, "check_output", lambda *a, **k: z.e.VERSION)
    monkeypatch.setattr(z.e.time, "sleep", lambda _: None)
    raw = {(k, r): {"evidence": "abc"} for k in z.p.reader.TICKETS for r in z.e.ORIGINS}
    task = z.p.reader.build(raw, ["abc"])
    first = next(iter(task.jobs.values()))
    task.jobs = dict([(j, b) for j, b in task.jobs.items() if b[:2] == first[:2]][:2])
    task.prompts = {j: task.prompts[j] for j in task.jobs}
    stage = tmp_path / "read"
    issued = z.e.play(task, stage, True)
    part, entries = z.e.play(task, stage, False)
    assert issued == (part, entries)
    assert set(entries) == set(map(tuple, task.jobs.values()))
    assert len(entries) == 2 and all(len(k) == 11 for k in entries)
    assert all(x["marks"]["votes"] == ["abc"] * 9 for x in part["records"].values())
