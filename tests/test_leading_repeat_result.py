"""R409. Second-pass gaps must not contaminate the first eligibility decision."""

from copy import deepcopy

import pytest

from scripts import leading_repeat_result as r


def test_second_denominator_monitored_even_when_first_is_complete(monkeypatch):
    targets = {str(i): {"service": str(i), "dispatch": "hold"} for i in range(10)}
    monkeypatch.setattr(r.prior.first.run, "verified", lambda: (targets, {}))
    monkeypatch.setattr(r.prior.first, "verified", lambda: {"labels": targets})
    miss = {"service": "other", "dispatch": "hold"}
    batch = {k: {"O": miss, "U": miss, "F": v, "V": v} for k, v in targets.items()}
    other = deepcopy(batch)
    usage = {"total": 40, "valid": 40}
    other["9"]["V"] = None
    for total, valid in [(40, 40), (39, 39)]:
        with pytest.raises(ValueError):
            r.report(batch, usage, other, {"total": total, "valid": valid})
    result = r.report(batch, usage, other, {"total": 40, "valid": 39})
    s = result["score"]
    assert s["advance"] and not s["passed"]
    assert s["initial"]["n"] == 10 and s["main"]["n"] == 9
    assert result["usage"]["two"]["valid"] == 39
    assert s["missing"]["V1"] == [] and s["missing"]["V2"] == ["9"]
    with pytest.raises(ValueError):
        r.report(other, {"total": 40, "valid": 39}, batch, usage)


def test_public_replay_when_sealed():
    if r.DIGEST is not None:
        p = r.verified()
        assert len(set(p["sources"])) == 5
        assert p["score"]["gate"] == r.prior.verified()["score"]["gate"]
        assert all(v["total"] == 56 for v in p["usage"].values())
        assert p["score"]["passed"] == all(p["score"]["final_gate"].values())
