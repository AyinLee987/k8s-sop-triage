"""The viewer must present the same observations, answers and uncertainty as the review."""

import json

import pytest
from test_basket_capture import capture

from scripts import basket_explorer as viewer


def test_originals_remain_indistinguishable_until_an_observation_is_replaced():
    a, b, c, d, e, f = viewer.collect(capture())
    assert a["original"] == b["original"]
    for panel in a, b:
        assert panel["first"] == {"step": 3, "reason": "reply_left_gap"}
        assert panel["original"]["steps"][-1]["known"] == ["POST", None, [2, 0]]
        assert [s["op"] for s in panel["review"]["steps"]] == ["http", "charge", "before"]
        assert panel["review"]["accepted"] and panel["additional"] == 1
    assert a["review"]["answer"] == ["POST", False, [2, 0]]
    assert b["review"]["answer"] == ["POST", True, [2, 0]]
    assert c["original"] == c["review"] and c["risk"] == 3 and c["first"] is None
    assert d["risk"] == 2 and d["first"]["step"] == 3 and d["kept"] == 1
    assert d["original"]["steps"][1]["need"] == 2
    assert [s["op"] for s in d["review"]["steps"]] == ["http", "order", "write"]
    assert e["original"]["answer"][0] == "POST" and e["review"]["answer"][0] == "GET"
    assert f["original"]["answer"][1] and f["review"]["answer"][1] is None
    assert e["additional"] == f["additional"] == 0


def test_standalone_bounded_output(tmp_path):
    src, dest = tmp_path / "matrix.json", tmp_path / "review.html"
    src.write_text(json.dumps(capture()), encoding="utf8")
    assert viewer.build(src, dest) == 6
    text = dest.read_text(encoding="utf8")
    assert "default-src 'none'" in text and "<!--BASKETS-->" not in text
    assert all(x not in text for x in ("before_write", "journey.", "requirements_sha256", "http://", "https://", "fetch("))
    assert "</script><script>" not in viewer.render(["</script><script>"])
    assert len(text.encode()) < 100_000
    with pytest.raises(FileExistsError):
        viewer.build(src, dest)
    with pytest.raises(ValueError):
        viewer.build(src, src)
