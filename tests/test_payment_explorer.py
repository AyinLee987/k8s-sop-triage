"""Check the projection from a synthetic review to an offline local payment explorer."""

import json
import re

import pytest
from test_payment_review import entries, sample

from scripts import payment_explorer as explorer


def _trace(tmp_path, raw=None, name="FL02-r2.json"):
    source = tmp_path / name
    source.write_text(json.dumps(sample() if raw is None else raw), encoding="utf8")
    return source


def test_self_contained_anonymous_intervals(tmp_path):
    source = _trace(tmp_path)
    out = tmp_path / "scratch" / "compare.html"
    assert explorer.build(source, out) == {"views": 1, "skipped": 0}
    text = out.read_text(encoding="utf8")
    assert "default-src 'none'" in text
    assert not re.search(r"\b(?:src|href)=|fetch\(|XMLHttpRequest|WebSocket|innerHTML", text)
    assert explorer.MARKER not in text
    for token in ("private", "internal-call", "2027-", "03:04:", "example.invalid", "placeorder"):
        assert token not in text.lower()
    data = json.loads(re.search(r'<script type="application/json" id="data">(.+?)</script>', text)[1])
    assert data == explorer.collect(source)
    group = data["groups"][0]
    assert group["name"] == "FL02-r2"
    assert group["checkout"] == {"call": 1, "visible_from": 2, "blocks": 3, "shown": 9, "available": 9}
    assert group["pairs"][0]["from_invoked_ns"] == 1_900_000
    assert group["pairs"][0]["charge"] == 1
    assert len(group["pairs"]) == 3
    with pytest.raises(FileExistsError):
        explorer.build(source, out)
    assert out.read_text(encoding="utf8") == text


def test_unusable_comparison_or_nonlearning_name_creates_no_file(tmp_path):
    dest = tmp_path / "audit.html"
    for source in (_trace(tmp_path, sample(entries(1000))), _trace(tmp_path, name="other.json")):
        with pytest.raises(ValueError):
            explorer.build(source, dest)
        assert not dest.exists()
    with pytest.raises(ValueError):
        explorer.build(_trace(tmp_path), dest.with_suffix(".json"))


def test_script_boundary_is_escaped_and_non_numeric_pair_data_is_rejected(tmp_path, monkeypatch):
    assert "</script><script>" not in explorer.render({"name": "</script><script>"})
    inspect = explorer.inspect

    def taint(raw, trace):
        note = inspect(raw, trace)
        note["comparisons"][0]["pairs"][0]["charge"] = "private"
        return note

    monkeypatch.setattr(explorer, "inspect", taint)
    with pytest.raises(ValueError):
        explorer.collect(_trace(tmp_path))
