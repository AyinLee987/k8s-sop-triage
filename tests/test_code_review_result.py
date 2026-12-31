"""R406. Do not fetch labels without all locked jobs or silently recode targets."""

import pytest

from scripts import code_review_result as r


def test_never_read_before_registration_lock(monkeypatch):
    def invalid():
        raise ValueError("registration incomplete")

    monkeypatch.setattr(r.run, "verified", invalid)
    monkeypatch.setattr(
        r.source, "Reader", lambda: pytest.fail("download started before verification")
    )
    with pytest.raises(ValueError, match="incomplete"):
        r.collect()


def test_match_including_missing():
    d = {
        "services": ["ts-a"],
        "pages": {"x": {"eligible": True}, "y": {"eligible": False}},
    }
    answers = {"x": None}
    usage = {"valid": 0, "total": 1}
    truth = {
        "x": {"service": "ts-a", "fault": "F4"},
        "y": {"service": "ts-missing", "fault": "f1"},
    }
    s = r.report(d, answers, usage, truth)["score"]
    assert s["missing"] == ["x"] and s["outside"] == ["y"] and not s["passed"]
    with pytest.raises(ValueError):
        r.report(d, answers, {"valid": 1, "total": 1}, truth)
    truth["x"]["fault"] = "label/corrupt"
    with pytest.raises(ValueError):
        r.report(d, answers, usage, truth)
