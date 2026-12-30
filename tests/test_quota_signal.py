import pytest

from scripts import quota_signal as q

source = q.source
name = "frontend"


def pair(t, service=name, old=1, new=2):
    return [
        [
            [i, t - 1, t],
            service,
            j,
            {"rev": r, "created": r, "basis": "spec", "copies": c, "limit": v},
        ]
        for i, j, r, c, v in [(4, old, 1, 0, 200), (5, new, 2, 1, 25)]
    ]


def probe(t, n=1, d=4, service=name, identity=2):
    return [[3, t - 1, t], service, identity, n, d, 30]


def choices(records, metric):
    return q.project({"turns": 10, "readings": metric, "rs": records})["choices"]


def test_different_projection_fields():
    test = {"gen": 2, "containers": [{"name": "server", "cpu_lim": "25m"}]}
    assert source.fields(test, "gen:.metadata.generation")["rev"] is None
    assert (
        source.fields(
            test, 'gen:.metadata.annotations["deployment.kubernetes.io/revision"]'
        )["rev"]
        == 2
    )
    assert source.fields(test, "")["limit"] == 25


@pytest.mark.parametrize("c", ["cpu_lim", "cpu_l", "cpuLim", "cpu"])
def test_container_scope(c):
    assert source.fields({c: "25m"}, "")["limit"] is None
    for name in ("sidecar", None, "server"):
        item = {"containers": [{"c": name, c: "25m"}]}
        assert source.fields(item, "")["limit"] == (25 if name == "server" else None)


@pytest.mark.parametrize("points", [(2, 4), (5, 3), (2, 2)])
def test_first_visible(points):
    a, b = points
    x = choices(pair(a), [probe(b)])
    assert x["top"]["visible"] == b
    assert x["drop"]["visible"] == a
    for k in ("paired", "adjacent"):
        assert x[k]["visible"] == max(a, b)
        assert x[k]["selected"] == name
    assert x["drop"]["pool"] == ([name] if b <= a else [])


@pytest.mark.parametrize(
    "metric",
    [
        probe(2, 0),
        probe(2, identity=1),
        probe(2, None, None),
        probe(3, service="cartservice"),
    ],
)
def test_positive_same_target(metric):
    x = choices(pair(2), [metric])
    assert x["drop"]["selected"] == name
    assert x["paired"] is None


def test_visible_sibling_and_tie():
    records = pair(3) + pair(3, "cartservice", 3, 4)
    rows = [probe(2), probe(2, service="cartservice", identity=4), probe(4, 2)]
    x = choices(records, rows)
    for option in x.values():
        assert option["selected"] is None and len(option["names"]) == 2
    y = choices(records, [rows[0], probe(3, 0, service="cartservice", identity=4)])
    assert y["drop"]["selected"] is None
    assert y["paired"]["selected"] == name


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("rev", 4, "nonadjacent"),
        ("copies", 2, "counts"),
        ("limit", None, "no_limits"),
        ("created", 1, "time_order"),
        ("basis", "status", "counts"),
    ],
)
def test_ordering(field, value, reason):
    rs = pair(2)
    rs[1][3][field] = value
    assert q.merge(rs) == (reason, None)


def test_created_only():
    rs = pair(3)
    rs[0][3]["rev"] = None
    x = choices(rs, [probe(3)])
    assert x["paired"]["evidence"]["method"] == "created"
    assert x["adjacent"] is None


def test_conflict_does_not_rewrite_history():
    rs = pair(2)
    extra = pair(3)[0]
    extra[3]["limit"] = 150
    assert q.merge([*rs, extra]) == ("conflict", None)
    assert choices([*rs, extra], [probe(3)])["drop"]["visible"] == 2
    assert choices([*rs, extra], [probe(3)])["paired"] is None


def test_no_claims():
    data = source.verified()
    results = q.verified()
    assert len(data) == len(results) == 42
    for k, item in data.items():
        assert set(item) == {"turns", "rs", "unknown", "readings", "queries"}
        assert results[k] == q.project({**item, "queries": []})
