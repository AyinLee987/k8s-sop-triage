"""Invented rankings for the three displayed windows."""

import json
from copy import deepcopy

import pytest

from scripts.scale_check_score import ARMS, WINDOWS, score


def _sample():
    labels = {
        "q015": {"service": "other", "fault": "x"},
        "q060": {"service": "emailservice", "fault": "x"},
        "new": {"service": "db", "fault": "y"},
    }
    boards = {
        "q015": [["emailservice_latency", 99], ["other_cpu", 42]],
        "q060": [["emailservice_latency", 99], ["other_cpu", 42]],
        "new": [["other_cpu", 30]],
    }
    items = {
        k: {
            w: {"boards": {arm: deepcopy(board) for arm in ARMS}, "flags": []}
            for w in WINDOWS
        }
        for k, board in boards.items()
    }
    items["q015"]["180"]["boards"]["floor"] = [["other_cpu", 42]]
    items["new"]["180"]["boards"]["floor"] = [["db-db_cpu", 30]]
    return items, labels


def test_gate_checks_main_window_and_only_new_top_gains():
    items, labels = _sample()
    items["q060"]["60"]["boards"]["floor"] = []
    original = deepcopy(items)
    out = score(items, labels)
    assert items == original
    json.dumps(out)
    assert out["passed"]
    row = out["windows"]["180"]["floor"]
    assert row["n"] == 3 and row["without_two"]["n"] == 1
    assert row["changed"] == ["new", "q015"]
    assert row["top"] == {"hit": 3, "gain": ["new", "q015"], "loss": [], "net": 2}
    assert row["coverage"] == {"hit": 3, "gain": ["new"], "loss": [], "net": 1}
    assert row["without_two"]["top"]["gain"] == ["new"]
    assert row["email_rank"] == {"q015": None, "q060": 1}
    items["new"]["180"]["boards"]["floor"] = []
    out = score(items, labels)
    assert out["windows"]["180"]["floor"]["top"]["net"] == 1
    assert not out["gate"]["new_gain"] and not out["passed"]


def test_another_column_of_same_service_does_not_preserve_the_signal():
    items, labels = _sample()
    board = [["emailservice_cpu", 25]] + [[f"s{i}_mem", 22 - i] for i in range(18)]
    items["q060"]["180"]["boards"]["floor"] = board
    out = score(items, labels)
    assert out["gate"]["no_loss"]
    assert not out["gate"]["kept_q060"] and not out["passed"]
    board.append(["emailservice_latency", 1])
    out = score(items, labels)
    assert out["passed"]
    assert out["windows"]["180"]["floor"]["email_rank"]["q060"] == 20


def test_abstention_on_mixed_or_full_ties_and_empty_board():
    items, labels = _sample()
    rows = items["q060"]["180"]["boards"]
    rows["floor"] = [["emailservice_latency", 9], ["other_cpu", 9]]
    rows["shift"] = [[f"emailservice_x{i}", 1] for i in range(20)]
    rows["drop"] = []
    out = score(items, labels)
    assert not out["gate"]["no_loss"] and not out["passed"]
    for arm in ("shift", "floor", "drop"):
        row = out["windows"]["180"][arm]
        assert row["missing"] == row["top"]["loss"] == ["q060"]
        assert row["coverage"]["loss"] == (["q060"] if arm == "drop" else [])
    rows["floor"][1][0] = "emailservice_mem"
    assert score(items, labels)["passed"]


def test_mismatched_labels_do_not_change_denominator():
    items, labels = _sample()
    del labels["q015"]
    with pytest.raises(ValueError):
        score(items, labels)
