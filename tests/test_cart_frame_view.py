"""Offline checks from synthetic HTTP/2 observations only."""

import json

import pytest

from scripts import cart_frame_result as model
from scripts.cart_frame_view import render
from tests.test_cart_frame_result import fixture


def sample():
    rows, frames = fixture()
    return {"rows": rows, "frames": frames, "result": model.replay(rows, frames)}


def payload(doc):
    html = render(doc)
    assert "__DATA__" not in html
    assert "default-src 'none'" in html and "src=" not in html
    return json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])


def test_timeout_pair_and_event_sources():
    data = payload(sample())
    assert data["pair"] == [17, 49]
    assert [r["seq"] for r in data["requests"]] == list(range(1, 113))
    a, b = (data["requests"][n - 1] for n in data["pair"])
    for r in (a, b):
        assert r["code"] == "DEADLINE_EXCEEDED" and r["http"] == 200
        assert r["client_rst"] == 8 and r["server_rst"] is None
    assert a["data_ms"] < a["client_ms"] < a["handed_ms"]
    assert b["data_ms"] is b["handed_ms"] is None
    assert b["client_ms"] < b["cache_handed_ms"] < b["logged_ms"]
    assert (a["at_return"], a["by_500"]) == ("outer", "outer")
    assert (b["at_return"], b["by_500"]) == ("unknown", "inner")


def test_defaults_follow_codes_and_decisions_ignore_arm():
    doc = sample()
    doc["rows"][16]["code"] = "OK"
    doc["rows"][48]["arm"] = "A"
    data = payload(doc)
    assert data["pair"] == [20, 52]
    assert data["requests"][48]["by_500"] == "inner"


def test_missing_and_zero_are_distinct_and_only_display_fields_embedded():
    doc = sample()
    doc["frames"][0].update(client_rst=0, client_rst_ms=0.0)
    doc["rows"][0].update(
        http=None, logged_ms=None, code="</script>", private="not-for-display"
    )
    data = payload(doc)
    first = data["requests"][0]
    assert first["client_rst"] == first["client_rst_ms"] == 0
    assert first["http"] is first["logged_ms"] is None
    assert first["code"] == "</script>" and "private" not in first


def test_misaligned_streams():
    doc = sample()
    doc["frames"].pop()
    with pytest.raises(ValueError):
        render(doc)
