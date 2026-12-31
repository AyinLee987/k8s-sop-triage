"""R403. Ensure only actual decisions and their input windows are displayed."""

import pytest

from scripts import handoff_review_view as r


def sample():
    labels = {k: {"service": "x", "fault": "disk"} for k in "abc"}
    pages = {k: {w: {} for w in ("60", "180", "600")} for k in "abc"}
    a = {"service": "z", "dispatch": "hold", "sha": "hidden", "evidence": "hidden"}
    first = {"a": a, "b": a, "c": None}
    second = {"a": dict.fromkeys("ABD", a), "b": {"A": None, "B": a, "D": a}}
    audit = {"a": {"J": {**a, "wrong": "both"}, "P": a}}
    return labels, pages, first, second, audit


def test_what_can_be_shown():
    args = sample()
    for n in (3, 4, 5):
        x = r.project(*args[:n])
        assert "hidden" not in r.h.encode(x)
        assert x["first"]["c"] is None
        assert len(x["pages"]["a"]) == n - 2
        assert len(x["pages"]["b"]) == min(2, n - 2)
        assert tuple(x["pages"]["c"]) == ("60",)
        assert (x["audit"] is None) == (n != 5)
        assert (x["second"] is None) == (n == 3)
    assert x["audit"]["a"] == {
        "J": {"wrong": "both", "service": "z"},
        "P": {"service": "z"},
    }


def test_invalid_trail():
    labels, pages, first, second, audit = sample()
    for b, c in [(None, audit), (second, {}), ({**second, "c": second["a"]}, None)]:
        with pytest.raises(ValueError):
            r.project(labels, pages, first, b, c)
