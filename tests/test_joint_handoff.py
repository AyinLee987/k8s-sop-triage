from pathlib import Path

import pytest

from scripts import joint_handoff as task

src = task.src


def test_design():
    d = task.checked()
    assert len(d["jobs"]) == 24 and d["seal"]["model"] == "gpt-6.2-sol"
    assert d["mapping"][src.PRIMARY] == {k: k for k in "NQEJ"}
    assert [k for k, v in d["mapping"].items() if v["J"] == "N"] == [
        "FV08-r2",
        "FV08-r3",
    ]
    for r in (1, 2):
        part = list(d["jobs"].values())[12 * (r - 1) : 12 * r]
        assert {v[2] for v in part} == {r}
        assert len({(x, y) for x, y, _ in part}) == 12


def test_blocks():
    scenes = task.checked()["scenes"]
    for s in scenes.values():
        assert src.sheet(s, "N") == []
        assert src.sheet(s, "J") == src.sheet(s, "Q") + src.sheet(s, "E")
        assert s["same_ids"] and s["sensitivity"] == [len(s["events"])] * 3
    focus = scenes[src.PRIMARY]
    assert focus["cpu"][0]["seen"] == 5 and focus["cpu"][0]["sample"] == [
        4,
        17,
        159,
        30,
    ]
    assert [v["line"] for v in focus["events"]] == [3, 4, 5]
    assert all(
        v["request"] == 17 and v["seen"] == 8 and v["offset_ms"] == -479198
        for v in focus["events"]
    )
    assert not scenes["FL08-r2"]["cpu"] and not scenes["FV08-r1"]["events"]


def test_locked_inputs_rebuild():
    cases = src.quota.source.verified()
    chosen = src.quota.verified()
    data = task.checked()
    for k, v in data["scenes"].items():
        assert src.cpu(cases[k], chosen[k]) == v["cpu"]


def test_marking_without_report(monkeypatch):
    monkeypatch.setattr(task.old.nic_workorder, "inspect", lambda _: {})
    scene = task.checked()["scenes"][src.PRIMARY]
    item = {"quote": "word", "action": "收回", "reason": "obs", "references": ["L01"]}
    rows = [
        item,
        {**item, "quote": "another", "references": ["L01", "L01"]},
        {**item, "quote": "absent", "references": ["X3"]},
        {**item, "quote": ""},
    ]
    doc = {"原稿": "another another\nword"}
    checks = task.inspect(doc, scene, "E", {"checks": rows, "report": "example"})[
        "checks"
    ]
    assert [c["quote"] for c in checks] == ["unique", "multiple", "missing", "empty"]
    assert checks[0]["line"] == 2 and checks[0]["refs"] == ["L01"]
    assert checks[1]["refs"] is None and checks[2]["refs"] is None
    assert (
        task.inspect(doc, scene, "N", {"checks": [item], "report": "example"})[
            "checks"
        ][0]["refs"]
        is None
    )


def test_prompt_and_grades():
    with pytest.raises(ValueError):
        task.prompt({"原工单": "FL08", "原稿": "x"}, {"cpu": [], "events": []}, "N")
    slots = {
        (src.PRIMARY, "Q", 1): "short answer",
        (src.PRIMARY, "J", 2): "other answer",
    }
    grade = task.grade(slots)
    assert grade.model == "gpt-6.3-astra" and len(grade.jobs) == 4
    assert all(
        src.PRIMARY not in text and "附表编号" not in text
        for text in grade.prompts.values()
    )
    assert all(
        text.count("short answer") + text.count("other answer") == 1
        for text in grade.prompts.values()
    )
    assert task.grade({}).jobs == {}


def test_runner_uses_only_missing(tmp_path: Path, monkeypatch):
    x = task.old.layout.Stage(
        "fixed", {}, {"001": ["X", "A", 1]}, {"001": "a"}, lambda j, v: v
    )
    called = []

    def runner(d, request, args):
        called.append(d)
        d.mkdir()

    monkeypatch.setattr(task.engine.cli, "_run", runner)
    monkeypatch.setattr(task.engine.audit, "session", lambda *args: {"issue": "broken"})
    first = task.execute(x, tmp_path, run=True)
    second = task.execute(x, tmp_path, run=True)
    assert first == second == {"001": {"issue": "broken"}}
    assert called == [tmp_path / "001"]
