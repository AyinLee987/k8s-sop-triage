from copy import deepcopy

import pytest

from scripts import replica_gap as g

NAME = "cartservice"


def rs(j=1, t=3, name=NAME, idx=1):
    return [
        [
            [j, t - 1, t],
            name,
            idx + i,
            {"rev": 5 + i, "created": i, "copies": None, "basis": None, "limit": v},
        ]
        for i, v in enumerate((300, 30))
    ]


def probe(j=2, t=4, name=NAME, idx=2, hit=1):
    return [[j, t - 1, t], name, idx, hit, 159, 30]


def request(j=1, t=3, rows=2, **changes):
    return {
        "pos": [j, t - 1, t],
        "rows": rows,
        "simple": True,
        "filter_only": False,
        "columns": [],
        "counts": 0,
        "unparsed": 0,
        **changes,
    }


def run(rows=None, metric=None, meta=None):
    return g.audit(
        {
            "rs": rows if rows is not None else rs(),
            "readings": metric if metric is not None else [probe()],
            "turns": 10,
            "unknown": 0,
        },
        meta if meta is not None else [request()],
    )


def test_first_seen_no_lookahead():
    x = run()
    assert x["history"][NAME]["first"]["projection"] == "omitted"
    assert x["history"][NAME]["first"]["add_column"] == 1
    assert x["choices"]["drop"]["at"] == 3
    assert x["choices"]["metric"]["at"] == 4
    assert x["choices"]["alone"]["selected"] == NAME
    assert run(metric=[])["choices"]["metric"] is None
    assert run(metric=[probe(t=2)])["choices"]["metric"]["at"] == 3


@pytest.mark.parametrize(
    "field,value",
    [("rev", 8), ("created", 0), ("limit", None), ("limit", 300), ("limit", 500)],
)
def test_no_direction(field, value):
    rows = rs()
    rows[1][3][field] = value
    assert not any(run(rows)["choices"].values())


def test_only_created():
    rows = rs()
    rows[0][3]["rev"] = None
    c = run(rows)["choices"]
    assert c["drop"] is None and c["wide_metric"]["at"] == 4
    rows[1][3]["created"] = None
    assert not any(run(rows)["choices"].values())


@pytest.mark.parametrize(
    "metric",
    [[probe(name="frontend")], [probe(idx=1)], [probe(hit=0)], [probe(idx=None)]],
)
def test_alignment(metric):
    assert run(metric=metric)["choices"]["metric"] is None


def test_old_seen():
    x = run(metric=[probe(), probe(idx=1, hit=0)])["choices"]
    assert x["metric"] and x["alone"] is None
    assert run(metric=[probe(), probe(t=5, idx=1)])["choices"]["alone"]


@pytest.mark.parametrize("t", [3, 4, 5])
def test_completed_in_batch_or_later(t):
    more = rs(3, t)
    for row, n in zip(more, (0, 1), strict=True):
        row[-1].update(copies=n, basis="status")
    x = run(rs() + more, meta=[request(), request(3, t, columns=["status"], counts=2)])
    a = x["history"][NAME]
    assert a["complete"] == t
    assert a["first"]["counts"] == (2 if t == 3 else 0)
    assert bool(x["choices"]["drop"]) == (t > 3)
    assert bool(x["choices"]["metric"]) == (t > 4)
    assert a["first"]["add_column"] == 1


def test_partial_known_not_missing():
    r = rs()
    r[1][3].update(copies=1, basis="spec")
    x = run(r, meta=[request(columns=["spec"], counts=1)])
    assert x["history"][NAME]["first"]["projection"] == "incomplete_response"
    assert x["history"][NAME]["first"]["counts"] == 1
    assert not any(x["choices"].values())


@pytest.mark.parametrize(
    "flags,projection",
    [
        ({"filter_only": True}, "filter_only"),
        ({"columns": ["status"], "counts": 2, "unparsed": 2}, "check_parser"),
        ({"columns": ["spec"]}, "incomplete_response"),
        ({"simple": False}, "unknown_shape"),
    ],
)
def test_new_column_requires_direct_projection(flags, projection):
    x = run(meta=[request(**flags)])
    assert x["history"][NAME]["first"]["projection"] == projection
    assert x["history"][NAME]["first"]["add_column"] is None
    if projection in ("filter_only", "check_parser"):
        assert not any(x["choices"].values())


def test_no_silent_merge():
    rows = rs()
    other = deepcopy(rows[1])
    other[-1]["limit"] = 40
    assert run(rows + [other], meta=[request(rows=3)])["history"] == {}
    rows[1][0] = [3, 2, 3]
    x = run(rows, meta=[request(rows=1), request(3, rows=1)])
    assert x["history"][NAME]["first"]["projection"] == "separate"


def test_initial_tie():
    rows = rs() + rs(name="frontend", idx=3)
    a = run(rows, meta=[request(rows=4)])
    assert a["choices"]["drop"]["selected"] is None
    assert a["choices"]["metric"]["selected"] == NAME


@pytest.mark.parametrize(
    "changes",
    [
        {"counts": 1},
        {"unparsed": 1},
        {"rows": 4},
        {"columns": ["other"]},
        {"pos": [2, 2, 3]},
        {"filter_only": 1},
    ],
)
def test_refuse_invalid_request_summary(changes):
    with pytest.raises(ValueError):
        run(meta=[request(**changes)])


def test_unmapped_values_block_future_proposals_only():
    meta = [
        request(),
        request(3, 4, rows=1, columns=["spec"], counts=1, unparsed=1, simple=False),
    ]
    data = {"rs": rs(), "readings": [probe()], "turns": 10, "unknown": 1}
    x = g.audit(data, meta)
    assert x["choices"]["drop"]["at"] == 3
    assert x["choices"]["metric"] is None


def test_already_supplied_counts():
    early = rs(4, 2)
    for row, n in zip(early, (0, 1), strict=True):
        row[-1].update(copies=n, basis="status", limit=None)
    x = run(
        rows=early + rs(), meta=[request(4, 2, columns=["status"], counts=2), request()]
    )
    slot = x["history"][NAME]
    assert slot["at"] == 3
    assert slot["first"]["counts_visible"] == 2
    assert slot["first"]["projection"] == "omitted"
    assert slot["complete"] == 3
    assert not any(x["choices"].values())
