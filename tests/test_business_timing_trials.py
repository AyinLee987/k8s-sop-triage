"""Hints only admit a paired comparison when the evidence and draft already match."""

from io import BytesIO

import pytest
from test_business_timing_shortcut import matched

from experiments.business import timing_pairs_capture as capture
from experiments.business import timing_session as session
from experiments.business import timing_trials as trials


def play(run, batch, ticket, mode, before, after, pages=("client",), extra=()):
    data = (
        [{"op": "read", "page": p} for p in pages]
        + [{"op": "draft", "locations": before}]
        + [{"op": "read", "page": p} for p in extra]
        + [{"op": "submit", "locations": after}]
    )
    incoming = BytesIO(b"".join(map(session._line, data)))
    session.play(run, ticket, batch / mode, incoming, BytesIO(), advice=mode == "hint")


def setup(tmp_path, *, mismatch=None):
    rows = matched()
    run = tmp_path / "capture"
    batches = [tmp_path / "batch1", tmp_path / "batch2"]
    capture.export(rows, run, matched=True)
    for i, (k, r) in enumerate(rows.items()):
        batch = batches[i % 2]
        answer = [] if r["target"] == "normal" else r["target"].split("+")
        play(run, batch, k, "control", None, answer if i != 1 else None)
        before = [] if mismatch == "draft" and i == 0 else None
        pages = ("server",) if mismatch == "first" and i == 0 else ("client",)
        play(
            run,
            batch,
            k,
            "hint",
            before,
            answer if i != 2 else None,
            pages,
            extra=() if pages == ("server",) else ("server", "residual"),
        )
    return run, batches


def test_raw_answers_can_be_right_without_unique_evidence(tmp_path):
    run, batches = setup(tmp_path)
    result = trials.compare(run, batches)
    groups = result["groups"]
    assert all(groups[key]["control"]["n"] == 11 for key in ("1", "2"))
    a, b, c = (groups["all"][k] for k in ("control", "hint", "contrast"))
    assert a["exact"] == b["exact"] == 21
    assert a["supported_exact"] < b["supported_exact"] == 21
    assert c["control_only"] == c["hint_only"] == 1
    assert c["identical_queries"] == 0 and c["identical_answer"] == 20
    assert c["suggestion_available"] == c["hint_matches"] == 16
    assert c["control_matches"] == 0
    assert a["queries"] == 22 and b["queries"] == 66
    assert a["before_draft_after_unique"] == b["before_draft_after_unique"] == 1
    assert b["after_unique"] > a["after_unique"] == 1


@pytest.mark.parametrize("reason", ["draft", "first"])
def test_different_prefix_is_not_a_pair(tmp_path, reason):
    run, batches = setup(tmp_path, mismatch=reason)
    with pytest.raises(ValueError, match="before review"):
        trials.compare(run, batches)


@pytest.mark.parametrize("bad", ["duplicate", "partial", "empty", "unequal", "extra", "tamper", "budget"])
def test_reject_incomplete_or_corrupt_aggregation(tmp_path, bad):
    run, batches = setup(tmp_path)
    hint = batches[0] / "hint"
    file = next(hint.iterdir())
    if bad == "duplicate":
        batches.append(batches[0])
    if bad == "partial":
        batches.pop()
    if bad == "empty":
        batches = []
    if bad == "unequal":
        file.unlink()
    if bad == "extra":
        (hint / "side.json").touch()
    if bad == "tamper":
        file.write_bytes(file.read_bytes().replace(b'"received":true', b'"received":false'))
    with pytest.raises(ValueError):
        trials.compare(run, batches, limit=2 if bad == "budget" else 3)
