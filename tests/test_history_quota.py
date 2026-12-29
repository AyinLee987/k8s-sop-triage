import pytest

from scripts import history_quota as q


def test_only_server_limits_are_checked():
    server = {
        "name": "server",
        "resources": {"limits": {"cpu": "250m"}, "requests": {"cpu": "20m"}},
    }
    sidecar = {"name": "sidecar", "resources": {"limits": {"cpu": "10m"}}}
    a = {}
    q.template(a, {"containers": [sidecar, server]})
    assert a["server"] == 250 and a["names"][0] == "sidecar"
    with pytest.raises(ValueError):
        q.template(a, {"containers": [server, sidecar]})
    b = {}
    q.template(b, {"containers": [sidecar]})
    assert "server" not in b
    c = {}
    q.template(
        c,
        {"containers": [{"name": "server", "resources": {"requests": {"cpu": "25m"}}}]},
    )
    assert "server" not in c


def test_no_ordering_or_conflicting_snapshots():
    r = {
        "a": {"revision": 3, "count": 0, "server": 200},
        "b": {"revision": 4, "count": 1, "server": 25},
    }
    assert q.pair(r) == ("a", "b", "revision", "server", 200, 25)
    r["b"]["revision"] = 5
    assert q.pair(r) is None
    del r["b"]["revision"]
    assert q.pair(r) is None
    r["a"]["created"] = "2025-11-25T09:15:00+00:00"
    r["b"]["created"] = "2025-11-25T09:14:59+00:00"
    assert q.pair(r) is None
    r["b"]["created"] = "2025-11-25T09:15:01+00:00"
    assert q.pair(r)[2] == "date"
    r["a"]["count"] = 1
    assert q.pair(r) is None


def test_earliest_named_pair_and_link():
    rows = [
        {"name": "s-aaaaaaaaa", "rev": "2", "replicas": 0, "cpu_lim": "300m"},
        {"name": "s-bbbbbbbbb", "rev": "3", "replicas": 1, "cpu_lim": "30m"},
    ]
    rs = [([3, 2, 3], rows)]
    metric = [([1, 1, 2], "s-bbbbbbbbb-abc12", 13, 148, 30)]
    v = q.evidence(rs, metric, "s")
    assert v["name_link"] and v["version"]["container"] == "first"
    extra = [
        {
            "name": r["name"],
            "containers": [{"name": "server", "limits": {"cpu": r["cpu_lim"]}}],
        }
        for r in rows
    ]
    rs.append(([7, 4, 5], extra))
    v = q.evidence(rs, metric, "s")
    assert v["version"]["at"] == [7, 4, 5] and v["version"]["container"] == "server"
    assert not q.evidence(rs, [([1, 1, 2], "s-aaaaaaaaa-abc12", 13, 148, 30)], "s")[
        "name_link"
    ]
    assert not q.evidence(rs, [], "s")["metric"]
    with pytest.raises(ValueError):
        q.evidence(rs + [([8, 5, 6], [{**rows[1], "cpu_lim": "31m"}])], metric, "s")


def test_ledger():
    data = q.h.get(q.cross.ROOT / "HOLMES_QUOTA.json")
    z = q.grade(data)
    cart = data["FL08-r3.2"]
    assert cart["metric"] == {"at": [5, 2, 3], "hit": 13, "total": 148, "window": 30}
    assert cart["creation"] == [7, 3, 4]
    assert cart["version"]["at"] == [8, 4, 5]
    assert z["at"]["FL08-r3.2"] == 5
    assert (
        z["flags"]["named_drop"]
        == z["flags"]["both"]
        == {"count": 6, "matched": 6, "others": [], "proposed": ["FL08-r3.2"]}
    )
    assert (
        len(z["flags"]["field"]["others"]) == 2 and z["flags"]["nonzero"]["count"] == 13
    )
    assert "FV02-r2.2" not in z["at"]


def test_genuine_time_and_link_required():
    data = q.h.get(q.cross.ROOT / "HOLMES_QUOTA.json")
    cart = data["FL08-r3.2"]
    cart["name_link"] = False
    assert "FL08-r3.2" not in q.grade(data)["at"]
    cart["name_link"] = True
    cart["metric"]["hit"] = 0
    assert "FL08-r3.2" not in q.grade(data)["at"]
    cart["version"]["at"] = [8, 4, 4]
    with pytest.raises(ValueError):
        q.grade(data)


def test_archive_matches():
    assert q.collect() == q.h.get(q.cross.ROOT / "HOLMES_QUOTA.json")
