"""Integration tests for the public R377/378 evidence and browser artifact."""

from copy import deepcopy

import pytest

from scripts import cart_switch_view as view

b = view.b
r = b.r
h = r.h


def test_crosscheck_monotonic_http_and_independent_span_projection():
    windows = r.verified()
    records = b.edges.verified()
    result = b.verified()
    assert len(records) == 192 and len(windows["pairs"]) == len(result["pairs"]) == 4
    assert any(w["omitted"] for w in result["windows"])
    assert not windows["eligible"] and not windows["advance"]
    for j, row in enumerate(result["windows"]):
        n = sum(row["unknown"].values())
        assert n == len(row["omitted"])
        assert all(1 <= k <= 24 for k in row["omitted"])
        assert n >= sum(bool(x.get("invalid")) for x in records[j * 24 : (j + 1) * 24])
    payload = view.payload()
    unknown = sum("reason" in row for row in payload["rows"])
    assert unknown == sum(len(w["omitted"]) for w in result["windows"])
    assert all(x["total"] == x["p"] + x["g"] for x in payload["rows"])


def test_reject_shifted_timing_or_reordering():
    data = h.get(b.edges.DOC)
    source = h.get(r.DOC)
    bad = deepcopy(data)
    row = next(x for x in bad["rows"] if not x.get("invalid"))
    row["http_ns"][0] += 1
    with pytest.raises(ValueError):
        b.edges.check(bad, source)
    data["rows"][0], data["rows"][1] = data["rows"][1], data["rows"][0]
    with pytest.raises(ValueError):
        b.edges.check(data, source)


def test_offline_view_matches_signed_source():
    html = view.render()
    assert html == view.DOC.read_text(encoding="utf8")
    assert "__TIMES__" not in html
    assert (
        "<script src" not in html and "http://" not in html and "https://" not in html
    )
    assert "traceparent" not in html and "sop-copy-" not in html
