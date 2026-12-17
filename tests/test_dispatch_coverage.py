"""Grade joining follows complete candidate selection. No real pilot files are read."""

import json
from hashlib import sha256

import pytest

from scripts import dispatch_coverage as tool


def _route(key):
    flags = dict.fromkeys(tool._PROFILES, False)
    if key == "candidate":
        flags.update(all=True, all_isolated=True)
    return {
        "route": key,
        "flags": flags,
        "total_tokens": 1,
        "manual_codes": ["selector", "selector"] if key == "manual" else [],
    }


def _label(passed):
    return {"passed": passed, "extra": not passed, "fates": ["找到"]}


def test_route_and_per_policy_denominators_are_different():
    screens = {f"FL01-r{i}.json": _route(k) for i, k in enumerate(tool._ROUTES)}
    labels = {n: _label(k % 2 == 0) for k, n in enumerate(screens)}
    data = tool.summarize(screens, labels)
    assert data["outside"]["runs"] == 4 and data["profiles"]["all"]["runs"] == 1
    assert sum(g["runs"] for g in data["routes"].values()) == len(screens)
    assert data["manual_codes"] == {"selector": 2}
    assert data["cohort"]["all_found_with_extra"] == 2
    assert data["profiles"]["fields"]["runs"] == 0
    assert "FL01" not in json.dumps(data) + tool.render(data)


@pytest.mark.parametrize("damage", ("label", "type", "route", "overlap", "empty"))
def test_no_partial_binding_or_overlapping_routes(damage):
    views = {"FL01-r1.json": _route("syntax")}
    labels = {"FL01-r1.json": _label(False)}
    if damage == "label":
        labels.clear()
    if damage == "type":
        labels["FL01-r1.json"]["passed"] = 1
    if damage == "route":
        views["FL01-r1.json"]["route"] = "unknown"
    if damage == "overlap":
        views["FL01-r1.json"]["flags"]["all"] = True
    if damage == "empty":
        labels.clear()
        views.clear()
    with pytest.raises(ValueError):
        tool.summarize(views, labels)


@pytest.mark.parametrize(
    "group,action,route",
    [
        ("syntax", "preview", "syntax"),
        ("tools", "manual", "manual"),
        ("tools", "preview", "preview"),
        ("nonfinal", "manual", "other"),
        ("none", None, "other"),
    ],
)
def test_backstop_uses_only_confirmed_hints(monkeypatch, group, action, route):
    monkeypatch.setattr(tool.holmes_io, "evidence_history", lambda _: [])
    monkeypatch.setattr(tool.dispatch_budget, "scan", lambda _: [])
    monkeypatch.setattr(tool.trajectory_cost, "audit", lambda _: ({"total_tokens": 1}, []))
    hints = [{"action": "preview", "confirmed": False, "code": "private"}]
    if action:
        hints.append({"action": action, "confirmed": True, "code": "selector"})
    monkeypatch.setattr(tool.review_queue, "freeze", lambda _: {"group": group, "hints": hints})
    result = tool._freeze({})
    assert result["route"] == route
    assert result["manual_codes"] == (["selector"] if route == "manual" else [])


def test_select_every_run_before_grades_and_bind_original_bytes(monkeypatch, tmp_path):
    names = ("FL01-r1.json", "FL01-r2.json")
    for i, n in enumerate(names):
        (tmp_path / n).write_bytes(json.dumps({"x": i}).encode())
    monkeypatch.setattr(tool.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(tool.trajectory_cost, "FILES", names)
    seen = []

    def select(raw):
        assert list(raw) == ["x"]
        seen.append(raw["x"])
        return _route("syntax" if raw["x"] else "candidate")

    def match(screens, digests, *, verify_snapshot):
        assert verify_snapshot and seen == [0, 1] and tuple(screens) == names
        assert digests == {n: sha256((tmp_path / n).read_bytes()).hexdigest() for n in names}
        return {n: _label(False) for n in names}, {}

    monkeypatch.setattr(tool, "_freeze", select)
    monkeypatch.setattr(tool.review_queue_audit, "checked_grades", match)
    assert tool.collect()["outside"]["failed"] == 1


def test_failure_does_not_write_a_partial_result(monkeypatch, capsys):
    def fail():
        raise ValueError("private-source")

    monkeypatch.setattr(tool, "collect", fail)
    with pytest.raises(SystemExit) as stop:
        tool.main(["--json"])
    result = capsys.readouterr()
    assert stop.value.code == 2 and not result.out and "private" not in result.err
