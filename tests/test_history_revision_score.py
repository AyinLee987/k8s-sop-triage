from copy import deepcopy

import pytest

from scripts import history_edits as t
from scripts import history_revision_score as score
from scripts import history_variants as variants


def test_fixed_assignment():
    labels, old, eligible, cues = score.assignment()
    assert (
        sum(map(bool, eligible.values())) == 15 and len(labels) == 19 and len(old) == 36
    )
    jobs = t.design(eligible, cues)
    assert len(jobs) == 68
    routes = variants.plan(eligible, cues, {k: [] for k in jobs})
    assert score.changes(routes, labels, "E") == {
        "papers": 8,
        "moved": 9,
        "history": 7,
        "true": [],
        "known_extra": 9,
        "wait": [["07", 2]],
        "unknown": 0,
    }
    assert score.changes(routes, labels, "A1")["moved"] == 0
    assert len(variants.design(routes)) == 88
    for k in routes:
        routes[k]["A2"] = eligible[k]
    recalls = score.changes(routes, labels, "A2")
    assert (
        len(recalls["true"]) == 6
        and len(recalls["wait"]) == 5
        and recalls["unknown"] == 2
    )


def test_count_paired():
    yes = {"success": True, "extra": 0}
    no = {"success": False, "extra": 3}
    before = {"A": yes, "B": no, "C": yes, "D": None}
    after = {"A": no, "B": yes, "C": None, "D": yes}
    assert score.compare(before, after) == {
        "n": 2,
        "base": 1,
        "now": 1,
        "gain": ["B"],
        "loss": ["A"],
        "missing": ["C", "D"],
        "extra": 3,
    }


def test_cost_rejects_tampered_issue():
    failed = {"marks": None, "issue": "exit", "usage": None}
    good = {"marks": [], "issue": "", "usage": [15, 3, 8]}
    assert score.cost({"k": good, "x": failed}) == {
        "valid": 1,
        "input": 15,
        "output": 3,
        "cache": 8,
        "exit": 1,
        "unknown": 1,
    }
    for row in (
        {**good, "marks": None},
        {**failed, "marks": []},
        {**good, "usage": [1, 0, 2]},
        {**good, "usage": None},
        {**good, "usage": [True, 0, 0]},
    ):
        with pytest.raises(ValueError):
            score.cost({"k": row})


def test_grades():
    _, old, eligible, cues = score.assignment()
    jobs = t.design(eligible, cues)
    routes = variants.plan(eligible, cues, {k: [] for k in jobs})
    good = {"marks": [], "issue": "", "usage": [17, 2, 9]}
    data = {"edit": {k: good for k in jobs}, "grade": {}}
    for k, (s, m, _) in variants.design(routes).items():
        n = len(score.grader._truth(old[s][0]))
        data["grade"][k] = {
            **good,
            "marks": {
                "causes": [["对", "对"]] * n,
                "success": not m,
                "strict": not m,
                "extra": int(bool(m)),
            },
        }
    summary = score.summarize(data)
    assert summary["reads"][0]["vs_original"]["E"]["now"] == 28
    assert summary["reads"][1]["vs_original"]["A1"]["now"] == 36
    for name, value in (
        ("extra", -1),
        ("extra", True),
        ("success", None),
        ("causes", [["错", "对"]]),
        ("causes", []),
    ):
        forged = deepcopy(data)
        forged["grade"]["001"]["marks"][name] = value
        with pytest.raises(ValueError):
            score.summarize(forged)


def test_locked_inputs():
    import re

    from scripts import history_revision_audit as audit

    assert audit.GRADE != audit.EDIT
    assert all(re.fullmatch(r"[0-9a-f]{64}", key) for key in [audit.GRADE, audit.EDIT])


def test_verify_cli_receipt(tmp_path, monkeypatch):
    import hashlib

    from scripts import history_revision_audit as audit

    h = t.h
    monkeypatch.setattr(h, "arguments", lambda folder, model, reader: ["codex", model])
    job = {"001": ["slot", "A", 1]}
    tasks = {"001": "example"}
    lock = h.digest([job, tasks])
    h.put(
        tmp_path / "freeze.json",
        {
            "sign": lock,
            "shape": h.digest(t.SHAPE),
            "model": h.EXECUTOR,
            "effort": "high",
        },
    )
    d = tmp_path / "001"
    d.mkdir()
    h.put(
        d / "input.json", {"prompt": "example", "model": h.EXECUTOR, "effort": "high"}
    )
    h.put(d / "schema.json", t.SHAPE)
    h.put(
        d / "exit.json",
        {"elapsed": 1, "status": 0, "args": h.digest(["codex", h.EXECUTOR])},
    )
    log = [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": h.encode({"move": [2]})},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 7, "output_tokens": 3, "cached_input_tokens": 4},
        },
    ]
    raw = "\n".join(map(h.encode, log)).encode()
    (d / "events.jsonl").write_bytes(raw)
    public = {"usage": [7, 3, 4], "marks": [2], "issue": ""}
    h.put(
        tmp_path / "summary.json",
        {
            "001": {
                **public,
                "status": 0,
                "time": 1,
                "sha": hashlib.sha256(raw).hexdigest(),
            }
        },
    )

    def read():
        return audit.check(
            tmp_path,
            h.EXECUTOR,
            t.SHAPE,
            job,
            tasks,
            lock,
            lambda s, x: t.inspect([2], x),
        )

    assert read() == {"001": public}
    (d / "events.jsonl").write_bytes(raw + b"\n")
    with pytest.raises(ValueError):
        read()
