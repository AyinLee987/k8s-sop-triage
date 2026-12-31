"""R336. Synthetic span views only. No warehouse, model or cluster inputs."""

import json

import pytest

from scripts.status_children import count

duckdb = pytest.importorskip("duckdb")
SPLIT = 1700000000
WIDTH = 600_000_000


def _span(span, status, parent=None, *, name="api", trace="T", offset=0):
    return trace, span, parent, name, SPLIT * 1_000_000 + offset, status


def _run(*rows):
    with duckdb.connect(config={"threads": 2}) as db:
        db.execute("""
            create table events(traceID varchar, spanID varchar, parentSpanID varchar,
                                serviceName varchar, startTime bigint, statusCode varchar)
        """)
        db.execute("create view raw as select * from events")
        if rows:
            db.executemany("insert into events values (?,?,?,?,?,?)", rows)
        result = count(db, SPLIT)
        assert json.loads(json.dumps(result)) == result
        assert db.execute("select count(*) from raw").fetchone() == (len(rows),)
        return result


def test_window_start_inclusive_boundary_and_cross_window_do_not_link():
    data = _run(
        _span("early", 500, name="outside", offset=-WIDTH - 1),
        _span("a", 500, name="frontendservice", offset=-WIDTH),
        _span("b", 500, "a", name="frontendservice", offset=-1),
        _span("c", 500, "b", name="frontend", offset=0),
        _span("d", 200, "c", name="frontend", offset=WIDTH - 1),
        _span("late", 500, "d", name="outside", offset=WIDTH),
    )
    assert data["invalid"] == [0, 0]
    assert list(data["services"]) == ["frontend", "frontendservice"]
    before, after = data["services"]["frontendservice"]
    assert before["main"] == [2, 2, 1] and before["has_child"] == [1, 1, 0]
    assert (
        after["main"]
        == after["known"]
        == after["no_unknown"]
        == after["has_child"]
        == [0, 0, 0]
    )
    assert data["services"]["frontend"][1]["main"] == [2, 1, 1]
    assert data["services"]["frontend"][0] == after


def test_known_errors_and_null_or_unparseable_status():
    unknown = [None, "", "oops", "NaN", "Inf", "-Infinity"]
    successes = [0, 200, " 201 ", 399]
    errors = [-1, 1, "199", 399.1, 400, 500]
    codes = unknown + successes + errors
    item = _run(*[_span(str(i), v) for i, v in enumerate(codes)])["services"]["api"][1]
    assert item["main"] == item["no_unknown"] == [16, 6, 6]
    assert item["known"] == [10, 6, 6] and item["has_child"] == [0, 0, 0]
    assert item["no_child_n"] == 16 and item["no_child_err"] == 6


def test_sibling_mixture_and_unknown_parent_only_count_once():
    rows = [_span("a", 500), _span("b", 400), _span("c", None), _span("d", 200)]
    for parent, codes in (
        ("a", [None, 500, 501, 200]),
        ("b", [None, None]),
        ("c", [200]),
        ("d", [404]),
    ):
        rows.extend(
            _span(f"{parent}-{i}", v, parent, name="other") for i, v in enumerate(codes)
        )
    observed = _run(*rows)
    assert observed == _run(*reversed(rows))
    assert observed["services"]["api"][1] == {
        "main": [4, 2, 1],
        "known": [3, 2, 1],
        "no_unknown": [2, 0, 0],
        "has_child": [4, 2, 1],
        "no_child_n": 0,
        "no_child_err": 0,
        "unknown_child_n": 2,
        "unknown_child_err": 2,
    }
    assert observed["services"]["other"][1]["main"] == [8, 3, 3]


def test_independent_denominators_do_not_rebuild_the_graph():
    data = _run(_span("a", 500), _span("b", 500, "a"), _span("c", None, "b"))
    item = data["services"]["api"][1]
    assert item["main"] == [3, 2, 1]
    assert item["known"] == [2, 2, 1]
    # b is dropped because c is unknown. Its failure still suppresses a.
    assert item["no_unknown"] == [2, 1, 0]
    assert item["has_child"] == [2, 2, 1]
    assert item["unknown_child_err"] == 1


def test_no_transitive_failure_and_no_matching_by_span_id_alone():
    data = _run(
        _span("parent", 500, "not-in-view"),
        _span("child", 200, "parent", name="other"),
        _span("grandchild", 500, "child", name="other"),
        _span("unrelated", 400, "parent", name="other", trace="elsewhere"),
        _span("child", 200, name="other", trace="elsewhere"),
    )
    assert data["invalid"] == [0, 0]
    assert data["services"]["api"][1]["has_child"] == [1, 1, 1]
    assert data["services"]["other"][1]["main"] == [4, 2, 2]


def test_uniqueness_is_global_even_for_duplicates_outside_both_windows():
    data = _run(
        _span("a", 500),
        _span("duplicate", 500, "a", offset=WIDTH),
        _span("duplicate", 500, "a"),
        _span("reused", 500, "a", offset=-1),
        _span("reused", 500, "a"),
        _span("orphan", 500, "duplicate"),
        _span("self", 400, "self"),
        _span("", 500),
        _span(None, 500, "a"),
        _span("empty", 500, "a", trace=""),
        _span("blank", 500, "a", trace=None),
    )
    assert data["invalid"] == [1, 6]
    item = data["services"]["api"][1]
    assert item["main"] == [3, 3, 3] and item["has_child"] == [0, 0, 0]
    assert item["no_child_err"] == 3


def test_no_spans_and_invalid_only_groups_keep_accounting():
    assert _run() == {"services": {}, "invalid": [0, 0]}
    data = _run(_span("", 200, name="isolated", offset=-1))
    assert data["invalid"] == [1, 0]
    assert all(window["main"] == [0, 0, 0] for window in data["services"]["isolated"])


def test_native_numeric_status_view():
    with duckdb.connect(config={"threads": 2}) as db:
        db.execute("""
            create view raw as
            select 'T' as traceID, i as spanID, null::varchar as parentSpanID,
                   'service' as serviceName, 0::bigint as startTime, code as statusCode
            from (values ('a',null),('b',0),('c',2),('d',399),('e',400)) t(i,code)
        """)
        window = count(db, 0)["services"]["service"][1]
        assert window["main"] == [5, 2, 2] and window["known"] == [4, 2, 2]
