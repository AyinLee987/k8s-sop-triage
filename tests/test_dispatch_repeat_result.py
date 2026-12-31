"""R411. Repeated services and dispatch harms must be on the same tickets."""

from scripts import dispatch_repeat_result as r


def test_shared_successes_misses_and_one_interrupted_read():
    row = {"a": "a", "b": "b", "send": True, "T": "c", "truth": "a"}
    rows = {"repaired": row, "lost": {**row, "truth": "b"}, "partial": row}
    score = r.first.scorer.score
    a = score(rows, dict.fromkeys(rows, "a"))
    b = score(rows, {"repaired": "a", "lost": "c", "partial": None})
    s = r.stable(a, b)
    assert s["H"]["gain"] == s["H"]["wrong_send_corrected"] == ["repaired"]
    assert s["P"]["loss"] == s["P"]["right_send_rejected"] == ["lost"]
    assert s["H"]["unpaired"] == ["partial"]
    assert not s["b"]["gain"]


def test_verified_repetition_when_sealed():
    if r.DIGEST is not None:
        d = r.verified()
        assert d["second"]["usage"]["total"] == 30
        assert set(d["compare"]) == {"R329", "R386"}
