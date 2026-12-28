import csv
import itertools
from pathlib import Path

import pytest

from scripts import cross_probe_eval as ev
from scripts import cross_probe_trial as t


def test_actual_inputs_shared_before_first_read():
    groups, counts = t.inputs()
    assert [counts["scope", key] for key in ev.ALL] == [12, 24, 6, 6, 6]
    assert len(groups) == 7 and sum(counts.values()) == 66
    assert len(set(t.ORDERS)) == 3
    assert len({m[0] for m in t.ORDERS}) == 3
    assert len(t.KEEP) == 63


def test_no_unread_branch_or_rationale():
    menu = t.ORDERS[0]
    out = {"action": "AY", "reason": "PRIVATE", "keep": "A"}
    children = t.split("scope", ev.ALL, [], out, t.inputs()[0])
    assert [k for k, _ in children] == ["BC", "ADE"]
    keys, history = children[0]
    prompt, shape = t.request("scope", menu, history)
    assert "PRIVATE" not in prompt
    assert "previous" in prompt and keys not in prompt.splitlines()[-1]
    assert shape["properties"]["action"]["enum"] == ["BX", "BY", "stop"]
    with pytest.raises(ValueError):
        t.request("scope", menu, history * 2)
    with pytest.raises(ValueError):
        t.request("scope", menu, [dict(history[0], hidden="y")])
    with pytest.raises(ValueError):
        t.split("scope", keys, history, out, t.inputs()[0])


def test_two_read_information_bound_by_independent_exhaustion():
    # Each first reading leads to at most two branches, each with its own second page.
    for index, first in enumerate(ev.PAGES):
        others = set(range(3)) - {index}
        results = []
        for low, high in itertools.product(others, repeat=2):
            codes = [
                (t.BITS[k][index], t.BITS[k][low if t.BITS[k][index] == "0" else high])
                for k in ev.ALL
            ]
            results.append(
                (
                    sum(codes.count(code) == 1 for code in codes),
                    -sum(codes.count(code) for code in codes),
                )
            )
        assert max(results) == ev.value(ev.ALL, ev.PAGES, 2, first)
    assert ev.best(ev.ALL, ev.PAGES, 2) == (3, -7)
    assert ev.best(ev.ALL, ev.PAGES, 3) == (5, -5)
    assert ev.baselines()["conditional_third"]["reads"] == 2.4
    assert ev.baselines()["random"]["unique"] == pytest.approx(5 / 3)


def test_ties_and_reductions_not_conflated():
    assert ev.value("BDE", ("AY", "BY"), 1, "AY") == ev.value(
        "BDE", ("AY", "BY"), 1, "BY"
    )
    assert ev.value("ABCD", ("AY", "BX"), 1, "stop") == (0, -16)
    assert ev.best("ABCD", ("AY", "BX"), 1) == (0, -8)
    assert ev.value(ev.ALL, ev.PAGES, 2, "BY") == (1, -9)
    assert not ev.possible(ev.ALL, ev.PAGES, 2, "D")
    assert ev.possible(ev.ALL, ev.PAGES, 2, "E")
    with pytest.raises(ValueError):
        ev.value("B", (), 0, "AY")
    with pytest.raises(ValueError):
        ev.possible("B", (), 0, "A")


def test_check_public_nodes_against_prior_information():
    with (Path(__file__).resolve().parents[1] / "docs/CROSS_PROBE_NODES.csv").open(
        encoding="utf-8", newline=""
    ) as f:
        data = list(csv.DictReader(f))
    assert len(data) == 27
    nodes = []
    for r in data:
        history = [
            {"read": v[:2], "observed": "慢" if v[-1] == "+" else "快"}
            for v in r["prefix"].split()
        ]
        node = ev.score_node(
            {
                "history": history,
                "cases": r["consistent"],
                "group": r["group"],
                "order": int(r["order"]) - 1,
                "given": {
                    "keep": r["said"],
                    "action": r["action"],
                    "network": t.NET[1],
                },
            }
        )
        assert {k: str(v) for k, v in node.items()} == r
        nodes.append(node)
    for i, miss in enumerate(["E", "B", "E"], 1):
        main = ev.paths(nodes, i, "scope")
        assert [r["key"] for r in main if r["missed"]] == [miss]
        assert not any(r["loss"] for r in main)


def test_public_replay_and_descriptive_weights(tmp_path):
    _, summary = ev.analyze(ev.replay())
    assert sum(summary["descriptive_batch_counts"].values()) == 54
    assert [r["unique_by_batch"] for r in summary["runs"].values()] == [42, 24, 42]
    assert [r["delivered"] for r in summary["runs"].values()] == [3, 3, 3]
    lines = ev.PUBLIC.read_text(encoding="utf8").splitlines()
    for bad in (
        lines[:-1],
        lines + [lines[-1]],
        [*lines[:1], lines[2], lines[1], *lines[3:]],
    ):
        path = tmp_path / "public.csv"
        path.write_text("\n".join(bad), encoding="utf8")
        with pytest.raises(ValueError):
            ev.replay(path)


def test_genuine_submission_error_preserved():
    node = ev.score_node(
        {
            "group": "scope",
            "cases": ev.ALL,
            "order": 0,
            "history": [],
            "given": {"action": "stop", "keep": "E", "network": t.NET[0]},
        }
    )
    assert node["loss"] == 3 and node["overclaim"] == 1
    with pytest.raises(ValueError):
        ev.score_node(
            {"group": "scope", "cases": "A", "order": 0, "history": [], "given": None}
        )
