"""Synthetic GET timings; no private logs or archive reads."""

import json

from scripts import cart_coexist_view as view

MS = 1_000_000


def row(seq, read=25, recommend=180, parent=310, window=1, cap=30):
    a = 5 * MS
    b = a + read * MS
    return {
        "seq": seq,
        "window": window,
        "cap": cap,
        "invalid": False,
        "outer_ns": (parent + 9) * MS,
        "parent_ns": parent * MS,
        "read": [a, b],
        "recommend": [b, b + recommend * MS],
        "unused": "not-for-view",
    }


def unknown(seq, duration):
    return {
        "window": 1,
        "seq": seq,
        "cap": 30,
        "invalid": True,
        "outer_ns": duration * MS,
    }


def embedded(html):
    assert "default-src 'none'" in html and "src=" not in html
    assert "__DATA__" not in html and "not-for-view" not in html
    return json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])


def test_exact_threshold_and_strict_majority(monkeypatch):
    rows = [
        row(1),
        row(2, read=50),
        row(3, read=100),
        row(4, parent=360),
        row(5, recommend=179),
    ]
    monkeypatch.setattr(view.model, "verified", lambda: {"rows": rows})
    data = embedded(view.render())
    assert data["points"]["1/1"]["recommend"] == [30 * MS, 210 * MS]
    for threshold, count in (("25", 3), ("50", 2), ("100", 1)):
        level = data["levels"][threshold]
        assert level["groups"]["30"]["qualified"] == 3
        assert level["groups"]["30"]["confirmed"] == count
        assert level["status"]["1/4"] == level["status"]["1/5"] == "outside"
    assert data["levels"]["50"]["status"]["1/1"] == "short"


def test_unknown_never_becomes_zero_and_upper_bounds_use_get_only():
    rows = [unknown(1, 205), unknown(2, 204), row(1, window=2, cap=300)]
    data = embedded(view._page(rows))
    assert "parent_ns" not in data["points"]["1/1"]
    assert list(data["points"]) == ["1/1", "1/2", "2/1"]
    for threshold, level in data["levels"].items():
        g = level["groups"]["30"]
        assert g["qualified"] == g["confirmed"] == 0
        assert g["unknown"] == g["possible"] == 2
        assert g["possible_with_clock_bound"] == int(threshold == "25")
        assert level["status"]["1/1"] == "unknown"
        assert level["groups"]["300"]["unknown"] == 0
