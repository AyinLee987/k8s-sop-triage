"""Only visible, unmatched, request-level error signals may receive the age hint."""

import pytest

from scripts import history_error_scope as m


def example():
    return {
        "level": "error",
        "error": "example",
        "timestamp": "1970-01-01T00:00:01Z",
        "session": "tester",
        "http.req.method": "GET",
        "http.req.path": "/cart",
    }


@pytest.mark.parametrize(
    "key,value,expected",
    [
        ("session", "x-liveness-probe", "background"),
        ("session", next(iter(m._AMBIENT)), "background"),
        ("session", "", "invalid"),
        ("http.req.path", "/product/ZZ00000010", "eligible"),
        ("http.req.path", "/cart/checkout", "route"),
        ("http.req.path", "/_healthz", "background"),
        ("timestamp", "1970-01-01T00:00:01", "undated"),
        ("error", " ", "invalid"),
        ("level", "warning", "invalid"),
    ],
)
def test_incomplete_signals(key, value, expected):
    assert m.status({**example(), key: value}, None) == expected
    assert m.status(example(), {"timestamp": "1970-01-01T00:00:02Z"}) == "order"


def test_seen_twice_then_paired_or_vetoed():
    pages = [({"issued": i}, {"one": {m.vf._ERROR: i + 10}}, None) for i in (1, 2)]
    facts = {("one", m.vf._ERROR): example()}

    def inspect(when, conflicts=()):
        return m.select((pages, facts, conflicts), when * m.a.NS)

    assert not inspect(61)[0]
    assert inspect(62)[0] == {"one": m.a.Row(1, 11, m.a.NS)}
    assert inspect(62, {"one"}) == ({}, {"conflict": 1})
    facts["one", m.vf._DONE] = {}
    assert inspect(62) == ({}, {"completion_present": 1})


def test_late_evidence_does_not_rewrite_earlier():
    a = m.a.Frame(3, 0, (), ())
    b = m.a.Frame(4, 0, (), ())
    t = m.trace([m.View(a, {"1": m.a.Row(10, 1, 1)}, {}), m.View(b, {}, {})], 2)
    assert t["C"] == 3 and t["B"] is None and t["remaining"] == 1
    assert t["distinct"] == t["retired"] == 1 and t["last"] == 0


def test_archived_replay():
    out = m.run()
    assert (
        m.h.digest(out)
        == "f4fb9a7331923edb54482be167723e129ca34676e06028147ae13af2fab1a2d7"
    )
    t = out["trace"]
    assert t["FL09-r2"]["C"] is None
    assert t["FL08-r1"]["first_refs"] == [(17, i) for i in [3, 4, 5]]
    assert t["FV01-r2"]["first_refs"] == [
        (16, i) for i in range(3, 16) if i not in (6, 9)
    ]
    assert t["FL08-r1"]["C"] == 8 and t["FV01-r2"]["C"] == 9
    both = out["counts"]["formal"] + out["counts"]["pilot"]
    assert both["C"] - both["B"] == 10
    assert both["distinct"] == 90 and not both["not_older"]
    assert both["last"] + sum(out["excluded"].values()) == both["visible_ids"]
