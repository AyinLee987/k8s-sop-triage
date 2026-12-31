"""Synthetic R414 selections and telemetry coverage. No external artifacts."""

import json

import pytest

from scripts.metric_streak_score import score


def page(pick):
    return {
        "picks": {
            "share": pick,
            "count": pick,
            "absent": None,
            "union": "docker_a",
            "up": pick,
            "absolute": "db_x",
        },
        "rows": {
            "docker_a": {"eligible": 5, "testable": 4, "hits": 2, "stable": True},
            "db_x": {"eligible": 3, "testable": 0, "hits": 0, "stable": None},
        },
    }


def inputs():
    pages = {"n1": page("docker_a"), "n2": page(None)}
    labels = {}
    flow = {}
    for i in range(1, 7):
        k = f"d{i:02d}"
        t = "docker_a" if i <= 3 else "db_x"
        pages[k] = page(t if i in (1, 2, 3, 6) else None)
        pages[k]["rows"]["db_x"] = {
            "eligible": 4,
            "testable": 3,
            "hits": 2,
            "stable": False,
        }
        labels[k] = {
            "component": t,
            "level": "pod" if i <= 3 else "service",
            "reason": "test",
        }
        flow[k] = "db_x" if i == 3 else "docker_a"
    return pages, labels, flow, ["d01"]


def test_counts_and_diagnostics():
    out = score(*inputs())
    assert out["passed"] and json.loads(json.dumps(out)) == out
    main = out["all"]["methods"]["share"]
    assert main["hit"] == 4 and main["by_level"] == {"pod": 3, "service": 1}
    assert main["gain"] == ["d03", "d06"] and not main["loss"]
    assert main["abstain"] == ["d04", "d05"]
    assert out["all"]["methods"]["absent"]["loss"] == ["d01", "d02"]
    assert out["short"]["ids"] == ["d01"]
    assert out["without_d06"]["methods"]["share"]["hit"] == 3
    assert out["coverage"]["winner_stable"]["d06"] is False
    controls = out["unlabelled"]
    assert controls["methods"]["share"]["rate"] == 0.5
    assert controls["by_level"]["service"]["no_testable_rate"] == 1
    assert controls["by_level"]["pod"]["columns"] == {
        "eligible": 10,
        "testable": 8,
        "hits": 4,
    }
    assert controls["by_level"]["pod"]["suggestions"]["share"] == 1


def test_correcting_only_d06_does_not_pass():
    p, l, f, s = inputs()
    f["d03"] = "docker_a"
    out = score(p, l, f, s)
    assert out["gate"]["beats_flow"] and not out["gate"]["without_d06"]
    assert not out["passed"]


def test_no_judgment_in_one_unlabelled_window_prevents_advance():
    p, l, f, s = inputs()
    p["n2"]["rows"]["docker_a"].update(testable=0, hits=0)
    out = score(p, l, f, s)
    assert out["unlabelled"]["no_testable"] == ["n2"]
    assert not out["passed"]
    del p["n2"]
    out = score(p, l, f, s)
    assert not out["gate"]["budget"] and not out["passed"]
    del p["n1"]
    out = score(p, l, f, s)
    assert out["unlabelled"]["methods"]["share"]["rate"] is None
    assert not out["passed"]


def test_both_offsets_must_be_met():
    for control in ("up", "absolute"):
        p, l, f, s = inputs()
        for k in l:
            p[k]["picks"][control] = l[k]["component"]
        out = score(p, l, f, s)
        assert not out["gate"]["offsets"] and not out["passed"]


def test_unobserved_target_does_not_drop_a_case():
    p, l, f, s = inputs()
    del p["d04"]["rows"]["db_x"]
    out = score(p, l, f, s)
    assert out["all"]["n"] == 6 and out["targets"]["d04"] is None
    del f["d01"]
    with pytest.raises(ValueError):
        score(p, l, f, s)
