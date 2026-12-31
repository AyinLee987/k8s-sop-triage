"""Rebuild the local page from R439's verified public observations."""

import json

from scripts import cart_stall_view as view


def extract(html):
    assert (
        "__DATA__" not in html and "default-src 'none'" in html and "src=" not in html
    )
    return json.loads(
        html.split('id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    )


def test_formal_only_and_golden_pair():
    study = view.model.verified()["formal"]
    html = view.render()
    assert html == view.model.DOC.with_suffix(".html").read_text(encoding="utf-8")
    data = extract(html)
    assert data["counts"] == study["counts"]
    assert len(data["rows"]) == 68
    for item, source in zip(data["rows"], study["rows"], strict=True):
        assert set(item) == {
            "seq",
            "arm",
            "client_ms",
            "server_ms",
            "control_ms",
            "round_ms",
            "ping_ms",
            "redis_us",
            "picks",
        }
        assert all(item[k] == source[k] for k in item if k != "picks")
        assert item["picks"] == view.model.answers(source)
    a, b = (data["rows"][i - 1] for i in (5, 13))
    assert a["redis_us"] == b["redis_us"] == 3
    assert a["round_ms"] < 1 and b["round_ms"] >= 150
    assert a["picks"]["execution"] == b["picks"]["execution"] == "A"
    assert a["picks"]["agreement"] == "A" and b["picks"]["agreement"] == "B"


def test_failed_check_has_no_vote_and_unused_fields_stay_private(monkeypatch):
    record = view.model.verified()
    record["formal"]["issues"].append(5)
    row = record["formal"]["rows"][4]
    row.update(trace="private-value", redis_us=None)
    monkeypatch.setattr(view.model, "verified", lambda: record)
    html = view.render()
    assert "private-value" not in html
    item = extract(html)["rows"][4]
    assert item["picks"] is None and item["redis_us"] is None
