import json

import pytest

from scripts import rpc_sessions as r
from scripts import rpc_tables as t


@pytest.mark.parametrize(
    "operation,expected",
    [
        ("foo.AService/Get", "aservice"),
        ("/foo.BService/Get", "bservice"),
        ("foo.CService/Get", None),
        ("foo.AService/Get/x", None),
        ("frontend", None),
        ("other/Call", None),
    ],
)
def test_exact_service_mapping(operation, expected):
    assert t.mapping(operation, ["aservice", "bservice"]) == expected


def test_no_tie_breaking_by_catalog_order_and_missing_windows():
    assert t.peak([(0, "a")]) is None
    assert t.peak([(2, "a"), (2, "b")]) is None
    assert t.peak([(2, "a"), (2, None)]) is None
    assert t.peak([(2, "a"), (2, "a")]) == "a"
    trace = [
        ["b", "foo.A/Method", [30, 0, 0], [30, 1, 0], 42],
        ["b", "foo.B/Method", None, [5, 5, 0], 0],
    ]
    result = t.simple(
        trace, ["a", "b"], {"a": [[0, 0], [10, 10]], "b": [[2, 1], [10, 2]]}
    )
    assert result == {
        "emitter": "b",
        "operation": "a",
        "increase": "a",
        "lines": "b",
        "rate": None,
        "covered": True,
    }
    assert not t.simple(trace, ["a", "b"], {})["covered"]


def test_mask_preserves_counts_order_and_operation_identity():
    trace = [
        ["a", "z.F/C", None, [5, 2, 1], 3],
        ["b", "z.F/C", None, [5, 2, 1], 4],
        ["b", "z.F/D", None, [5, 2, 1], 3],
    ]
    view = t.packet(trace, "u099")
    assert view == t.packet(trace, "u099") and view["T"] == trace
    assert view["M"][0][1] == view["M"][1][1] != view["M"][2][1]
    for x, y in zip(trace, view["M"], strict=True):
        assert x[0] == y[0] and x[2:] == y[2:]
        assert x[1] not in str(view["M"])


def test_actual_dossiers_are_paired_and_do_not_include_labels():
    names, pages = t.prepare()
    task = r.task(names, pages)
    assert task.seal()["effort"] == "high" and len(task.jobs) == 60
    assert sum(x[-1] == "M" for x in list(task.jobs.values())[::2]) == 15
    for j, (k, mode) in task.jobs.items():
        text = task.prompts[j]
        entry = json.loads(text.splitlines()[-1])
        assert k not in text and list(entry) == ["候选", "追踪"]
        assert entry["追踪"] == pages[k][mode]
        if mode == "M":
            assert all(
                a[1].startswith("op-") and "/" not in a[1] for a in entry["追踪"]
            )


def test_two_reviews_share_the_first_reply_even_when_the_control_is_empty():
    names, pages = t.prepare()
    reply = {"service": "frontend", "dispatch": "hold", "evidence": "count"}
    first = {("u001", "M"): reply, ("u002", "T"): reply}
    logs = {k: {"frontend": [[1, 0], [3, 1]]} for k in pages}
    task = r.task(names, pages, first, logs)
    assert len(task.jobs) == 4
    assert {a[-1] for k, a in list(task.jobs.values())[::2]} == {"L", "P"}
    for j, (k, mode) in task.jobs.items():
        entry = json.loads(task.prompts[j].splitlines()[-1])
        assert entry["原登记"] == first[k, mode[0]]
        assert entry["追踪"] == pages[k][mode[0]]
        assert entry["补充表"] == (logs[k] if mode.endswith("L") else {})
