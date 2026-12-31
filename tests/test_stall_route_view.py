"""Rebuild the R445 page using only its sealed, public measurements."""

import json

from scripts import stall_route_view as view


def embedded(html):
    assert "__DATA__" not in html and "default-src 'none'" in html
    assert "src=" not in html and "https://" not in html
    obj = json.loads(
        html.split('id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    )
    rows = obj["rows"]
    return {r["seq"]: r for r in rows}, obj["counts"]


def test_sealed_page_order_measurements_and_default_pair():
    html = view.render()
    assert html == view.model.DOC.with_suffix(".html").read_text(encoding="utf-8")
    study = view.model.verified()["formal"]
    rows, counts = embedded(html)
    assert counts == study["counts"]
    assert len(rows) == 100 and list(rows) != sorted(rows)
    for r in study["rows"]:
        client = r["client_ms"] - r["control_ms"]
        assert rows[r["seq"]] == {
            "seq": r["seq"],
            "arm": r["arm"],
            "client": client,
            "wire": r["round_ms"],
            "ping": r["ping_ms"],
            "direct": r["bypass_ms"],
            "picks": view.model.predict(
                client, r["round_ms"], r["ping_ms"], r["bypass_ms"]
            ),
        }
    for n, arm in [(5, "C"), (21, "B")]:
        r = rows[n]
        assert r["wire"] >= 100 and r["ping"] >= 100
        assert (r["direct"] >= 100) == (n == 21)
        assert r["picks"]["same"] == "B"
        assert r["picks"]["pair"] == r["arm"] == arm


def test_picks_ignore_label_and_position_and_skip_invalid(monkeypatch):
    data = view.model.verified()
    formal = data["formal"]
    a, b = formal["rows"][4], formal["rows"][20]
    a["arm"] = "B"
    a["trace"] = "omit-this"
    formal["rows"].reverse()
    formal["issues"].append(b["seq"])
    monkeypatch.setattr(view.model, "verified", lambda: data)
    html = view.render()
    assert "omit-this" not in html
    rows, _ = embedded(html)
    assert rows[5]["picks"]["pair"] == "C"
    assert rows[21]["picks"] is None
