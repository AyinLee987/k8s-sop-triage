import pytest

from scripts import stall_routes as t


def test_balance_and_controls():
    w = t.host.route_windows()
    assert w == "HCHAHBHBHCHAHAHBHCHAHBHCH"
    assert w[::2] == "H" * 13
    for i in range(1, 25, 6):
        assert set(w[i : i + 6 : 2]) == set("ABC")
    assert len(t.host.ROUTE_FORMAL) == 100


@pytest.mark.parametrize(
    "obs,pair,triple,same",
    [
        ((149.99, 200, 200, 0), "H", "H", "H"),
        ((150, 99, 99, 99), "A", "A", "A"),
        ((150, 100, 100, 100), "B", "B", "B"),
        ((150, 100, 100, 99), "C", "C", "B"),
        ((150, 100, 99, 99), "C", "?", "?"),
        ((150, 99, 99, 100), "?", "?", "A"),
        ((150, 99, 100, 99), "A", "?", "?"),
    ],
)
def test_predict(obs, pair, triple, same):
    out = t.predict(*obs)
    assert (out["pair"], out["triple"], out["same"]) == (pair, triple, same)


def test_no_cross_route_or_duplicate_measurements():
    peers = {"bridge": "a", "relay": "b", "redis": "c"}
    tag = "4" * 32
    sample = [{"trace": tag}]
    log = [
        [0, 0, 0, cmd, peer]
        for cmd, peer in [
            (["HMGET", "warm"], "b:1"),
            (["PING"], "a:3"),
            (["PING"], "b:2"),
            (["HMGET", "d" + tag], "b:1"),
            (["PING", "p" + tag], "b:2"),
            (["PING", "q" + tag], "a:3"),
        ]
    ][::-1]
    assert t.verify_links(sample, log, peers) == 1
    for bad in (log + log[:1], log[:3] + log[4:], log[1:]):
        with pytest.raises(ValueError):
            t.verify_links(sample, bad, peers)
    for peer in ("b:1", "b:2", "b:3", "a:9"):
        log[0][4] = peer
        with pytest.raises(ValueError):
            t.verify_links(sample, log, peers)


def test_observed_redis_reads_without_exposing_peers():
    d = t.verified()
    assert d["smoke"]["quality"] and not d["smoke"]["passed"]
    r = d["formal"]
    assert r["quality"] and r["passed"] == ["pair", "triple"]
    assert len(r["windows"]) == 25
    assert r["counts"]["same"]["C"] == {"B": 16}
    assert r["counts"]["pair"]["C"] == {"C": 16}
    assert r["counts"]["pair"] == r["counts"]["triple"]
    x, y = (r["rows"][i - 1] for i in (5, 21))
    assert all(abs(x[k] - y[k]) < 0.2 for k in ("round_ms", "ping_ms"))
    assert x["bypass_ms"] < 1 and y["bypass_ms"] >= 275
    assert not t.checked({**x, "bypass_skew_ms": 5}, r["control"][4])
    assert not t.checked({**x, "bypass_ms": float("nan")}, r["control"][4])
    assert not t.checked(x, {**r["control"][4], "confirmed": False})
