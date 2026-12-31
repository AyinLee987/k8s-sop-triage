from scripts.dependency_windows import Span, window


def span(s, p, svc, to, tid="x", end=-10, failed=False):
    return Span(tid, s, p, svc, to + "/run" if to else None, to, end, failed)


def branch():
    return [
        span("vote", None, "web", "new", end=-2, failed=True),
        span("a", "vote", "new", "new"),
        span("b", "a", "new", "old"),
        span("c", "b", "old", "old", end=-3, failed=True),
    ]


def test_count_identical_direction_once_per_trace():
    rows = branch() + [span("d", "a", "new", "old"), span("e", "d", "old", "old")]
    d = window(rows, set(), pick="new")
    assert d["pairs"] == d["proxy"] == {"web>new": 1, "new>old": 1}
    assert d["earlier"] == d["linked"] == {"new>old": 1}
    assert d["seen"] == {"old": 1, "new": 1, "web": 1}


def test_only_ancestor_can_be_a_vote():
    rows = branch()
    rows[1] = rows[1]._replace(parent="other")
    d = window(rows, set(), pick="new")
    assert d["pairs"] == {"new>old": 1}
    assert d["linked"] == {} and d["missing_parent"] == 1
    rows[1] = rows[1]._replace(parent="vote", tid="diff")
    assert not window(rows, set(), pick="new")["linked"]


def test_reused_id_missing_kind_and_ambiguous_retry():
    rows = branch()
    d = window(rows, {("x", "b")}, pick="new")
    assert d["duplicates"] == 1 and "new>old" not in d["pairs"]
    d = window(rows + [span("second", "b", "old", "old")], set(), pick="new")
    assert d["ambiguous_parents"] == 1 and not d["linked"]
    d = window(rows + [span("c", "b", "old", None)], set(), pick="new")
    assert d["duplicates"] == 2 and not d["linked"]


def test_no_cross_clock_assumption_or_cycles():
    rows = branch()
    rows[-1] = rows[-1]._replace(stop=-2)
    d = window(rows, set(), pick="new")
    assert not d["earlier"] and d["linked"]
    rows[0] = rows[0]._replace(parent="c")
    d = window(rows, set(), pick="new")
    assert d["cyclic_pairs"] == 2 and not d["pairs"]


def test_unknown_service_and_mismatched_operation_do_not_create_edge():
    rows = branch()
    rows[2] = rows[2]._replace(method="old/other")
    d = window(
        rows + [span("", None, "unknown", None), span("extra", None, None, None)],
        set(),
        pick="new",
    )
    assert d["invalid"] == d["unmapped"] == 1 and not d["linked"]
    assert d["proxy"]["new>old"] == 1 and "new>old" not in d["pairs"]


def test_completion_boundaries_future_duplicate_and_independent_counts():
    import pytest

    pa = pytest.importorskip("pyarrow")
    from scripts import dependency_verify as other
    from scripts import dependency_windows as w

    raw = [
        ("b", "parent", None, "new", "Old/run", -360, 0),
        ("b", "child", "parent", "old", "/Old/run", -61, 0),
        ("b", "child", "parent", "old", "/Old/run", -59, 0),
        ("x", "vote", None, "frontendservice", "New/run", -1, 500),
        ("v", "vote", None, "frontendservice", "New/run", -1, 500),
        ("x", "a", "vote", "new", "New/run", -60, 0),
        ("x", "b", "a", "new", "Old/run", -10, 0),
        ("x", "c", "b", "old", "Old/run", -9, 500),
        ("x", "c", "b", "old", "Old/run", 0, 500),
    ]
    table = pa.Table.from_pylist(
        [
            {
                "traceID": t,
                "spanID": s,
                "parentSpanID": p,
                "serviceName": name,
                "operationName": op,
                "duration": 3,
                "startTime": (500 + end) * 10**6 - 3,
                "statusCode": code,
            }
            for t, s, p, name, op, end, code in raw
        ]
    )
    names = ["frontend", "new", "old"]
    ref = {
        "rpc": {
            "pick": "new",
            "votes": {"new": 2, "old": 1},
            "unknown": 0,
            "tie": False,
        }
    }
    value = w.extract(table, names, 500, ref)
    assert value["history"]["full"] and value["history"]["pairs"] == {"new>old": 1}
    assert value["alarm"]["duplicates"] == 1
    assert value["alarm"]["earlier"] == {"new>old": 1}
    assert other.check(table, names, 500, ref, value)
