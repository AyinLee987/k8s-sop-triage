"""R409. Verify totals even when the missing registration is masked in display."""

import pytest

from scripts import leading_name_result as r


def test_counts_distinguish_valid_registrations_from_shared_cases(monkeypatch):
    pick = {"service": "a", "dispatch": "hold"}
    choices = {"x": pick, "y": pick}
    monkeypatch.setattr(r.first.run, "verified", lambda: (choices, {}))
    monkeypatch.setattr(r.first, "verified", lambda: {"labels": choices})
    rows = {k: dict.fromkeys("OFUV", pick) for k in choices}
    rows["x"]["F"] = None
    result = r.report(rows, {"total": 8, "valid": 7})
    assert result["score"]["main"]["ids"] == ["y"]
    assert result["score"]["missing"]["F1"] == ["x"]
    assert not result["score"]["advance"]
    for n, v in [(7, 7), (8, 8), (8, 4)]:
        with pytest.raises(ValueError):
            r.report(rows, {"total": n, "valid": v})


def test_public_first_pass_recomputes_if_sealed():
    if r.DIGEST is not None:
        result = r.verified()
        assert result["score"]["n"] == 14
        assert result["usage"]["total"] == 56
        assert result["score"]["final_gate"] is None
        assert result["score"]["advance"] == all(result["score"]["gate"].values())
