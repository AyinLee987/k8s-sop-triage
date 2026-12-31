"""Check all overlap plots against the public, verified time records."""

import json
from collections import Counter

from scripts import cart_overlap as model
from scripts.cart_overlap_view import render


def payload():
    html = render()
    assert (
        "__DATA__" not in html and "default-src 'none'" in html and "src=" not in html
    )
    return json.loads(
        html.split('type="application/json">', 1)[1].split("</script>", 1)[0]
    )


def test_all_intervals_and_decision_totals():
    d = model.verified()
    data = payload()
    cases = data["cases"]
    assert data["eps"] == list(model.EPS) and data["tol"] == model.TOL
    rows = {r["seq"]: r for r in model.source.verified()["rows"]}
    assert len(cases) == len(d["times"]) == 32
    for v in d["times"]:
        item = cases[str(v["seq"])]
        row = rows[v["seq"]]
        assert item["start"] == v["start_ns"]
        for f, key in [
            ("finish", "logged_ms"),
            ("client", "client_ms"),
            ("server", "server_ms"),
        ]:
            assert item[f] == round(row[key] * model.MS)
        for mode in model.MODES:
            for eps in model.EPS:
                assert item["bounds"][mode][str(eps)] == model.interval(
                    row, v, mode, eps
                )
    for mode, group in d["result"]["counts"].items():
        for eps, totals in group.items():
            choices = Counter(
                c["bounds"][mode][eps]["decision"] for c in cases.values()
            )
            assert dict(choices) == totals["total"]


def test_long_processing_time_alone_does_not_prove_overlap():
    cases = payload()["cases"]
    for k, ns in [("49", 96204310), ("65", 96122893)]:
        item = cases[k]
        assert item["server"] > item["client"]
        bounds = item["bounds"]
        assert bounds["duration"]["25"]["decision"] == "unknown"
        assert bounds["finish"]["25"]["ns"][0] == ns
        assert bounds["finish"]["25"]["decision"] == "inner"
        assert bounds["finish"]["100"]["decision"] == "unknown"
    assert cases["17"]["bounds"]["duration"]["25"]["decision"] == "outer"
