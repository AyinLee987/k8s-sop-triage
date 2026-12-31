import pytest

from scripts import dispatch_line_run as run
from scripts import dispatch_lines as d


def test_different_positions_do_not_collapse():
    page = {"号": 1, "工具": "logs", "回包": ["same\n\nsame", "same"]}
    record = {
        "工单": {"反馈": "ok"},
        "候选": [],
        "附表": [{"号": 101, "service": "svc"}],
        "查询": [page],
    }
    early, lines = d.number(record)
    assert lines == {
        1: ["ticket", 1],
        101: ["panel", 101],
        1001: ["logs", 1, 1, 1],
        1002: ["logs", 1, 1, 3],
        1003: ["logs", 1, 2, 1],
    }
    record["查询"].append({**page, "号": 2})
    full, later = d.number(record)
    assert full["查询"][:1] == early["查询"]
    assert lines.items() <= later.items() and later[1004] == ["logs", 2, 1, 1]


def test_repeats_reverse_model_order():
    lock = d.verified()
    seq = list(lock["jobs"].values())
    for k in lock["points"]:
        pair = [(m, x) for case, phase, m, x in seq if case + phase == k]
        assert pair in [
            [("S", "1"), ("A", "1"), ("A", "2"), ("S", "2")],
            [("A", "1"), ("S", "1"), ("S", "2"), ("A", "2")],
        ]
    assert len(seq) == 88


@pytest.mark.parametrize(
    "edit,issue",
    [
        ({"line": True}, "reference"),
        ({"line": 17}, "reference"),
        ({"mechanism": "unknown"}, "form"),
        ({"service": "x"}, "form"),
        ({}, ""),
    ],
)
def test_only_valid_single_primary_line(edit, issue):
    item = {
        "service": d.SERVICES[0],
        "action": "dispatch",
        "mechanism": "network",
        "line": 1,
        **edit,
    }
    assert run.parse({"entries": [item]}, {1})["issue"] == issue
    assert run.parse({"entries": [item, item]}, {1})["issue"]
    assert run.parse({"entries": []}, {1})["choices"] == {}
