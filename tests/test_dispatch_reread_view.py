"""R410 and R411 share one projection but never pool their denominators."""

import json

import pytest

from scripts import dispatch_reread_view as v


def test_changed_only_projection_keeps_pass_order_and_withholds_free_text():
    row = {
        "a": "a",
        "b": "b",
        "truth": "c",
        "send": False,
        "T": "d",
        "M": None,
        "old": "a",
        "new": "b",
        "why": "private",
    }
    src = {"R405": {"t030": row, "t031": {**row, "b": "a"}}, "R329": {"q001": row}}
    batches = [{"picks": {"R329": {"q001": pick}}} for pick in ("c", None)]
    out = v.project(src, batches)
    assert set(out) == {"q001", "t030"}
    assert out["t030"]["p"] == ["a", "b"] and out["q001"]["p"] == ["c", None]
    assert "private" not in json.dumps(out)
    batches[1]["picks"]["R329"]["q002"] = "extra"
    with pytest.raises(ValueError):
        v.project(src, batches)


def test_avoid_ambiguous_anchors():
    r = {"a": "a", "b": "b", "truth": "b", "T": "a", "M": "b", "send": True}
    with pytest.raises(ValueError):
        v.project(
            {g: {"z": r} for g in ["R329", "R386"]},
            [{"picks": {g: {"z": "b"} for g in ("R329", "R386")}}],
        )


def test_published_view_preserves_all_verified_picks():
    if v.repetition.DIGEST is None:
        return
    rendered = v.render()
    assert rendered == v.DOC.read_text(encoding="utf8")
    front, back = v.TEMPLATE.read_text(encoding="utf8").split("__DATA__")
    data = json.loads(rendered[len(front) : -len(back)])
    assert len(data) == 47
    assert all(len(row["p"]) == 2 for row in data.values())
    assert data["t090"]["truth"] == "ts-auth-service"
    assert data["q049"]["b"] == data["q049"]["T"] == "checkoutservice"
    assert data["t002"]["site"] == "R386"
    assert "https:" not in rendered
