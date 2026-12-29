"""Test empty and excluded traces without relying on cluster timing."""

from xml.etree import ElementTree

from scripts import currency_probe_plot as plot


def fixture():
    groups = {}
    for item in plot.summary.ORDER:
        field = {"slow25": 111, "n": 125}
        groups[item] = {
            "scheduled": 6,
            "included": 6,
            "p95_ns": [20_200_000, 301_950_000],
            "rpc": {"n": 1440},
            "rpc_slow": 1320,
            "bursts": 122,
            "probe": field,
            "tcp": field,
            "periods": 2500,
            "hits": 1904,
        }
    rows = [
        {
            "window": i,
            "batch": b,
            "type": "entry" if i in (2, 4) else "quota",
            "side": "A",
        }
        for b in (1, 2)
        for i in range(1, 6)
    ]
    peek = {"hits": [[1, 2], [1, 4]], "false": [[1, 1]], "none": [[1, 3], [1, 5]]}
    return {
        "rows": rows,
        "groups": groups,
        "policies": {"25": dict.fromkeys(("probe", "cfs", "tcp"), peek)},
    }


def test_chart():
    result = fixture()
    out = plot.display(result)
    assert "未测试 Agent" in out and "慢探针" in out
    assert out.count(">命中<") == 6 and out.count(">缺测<") == 15
    assert "20.2 至 301.9" in out or "20.2 至 302.0" in out
    assert plot.p95([]) == "—" and plot.ratio(0, 0) == "—"
    assert ElementTree.fromstring(out).tag.endswith("svg")


def test_verified_currency_chart():
    raw = plot.summary.h.get(plot.summary.replay.FILE)
    assert plot.render(raw) == plot.FILE.read_text(encoding="utf8")
    result = plot.summary.summarize(raw)
    assert result["excluded"] == [[], []]
    assert result["gate"]["passed"]
    assert result["groups"]["quota"]["bursts"] == 197
    assert result["groups"]["quota"]["probe"]["slow25"] == 5
    assert result["policies"]["25"] == result["policies"]["100"]
    for m in ("25", "100"):
        table = result["policies"][m]
        assert table["probe"] == table["tcp"]
        assert len(table["probe"]["hits"]) == 4 and len(table["cfs"]["hits"]) == 2
        assert table["probe"]["false"] == []
