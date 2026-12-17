"""Reject false credit, early receipts or changes to a neighboring service request."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest

from scripts import decision_field_controls as lab


def _pair(pause, position):
    latest = {
        "turn": 2,
        "position": position,
        "issued": position + 1,
        "kind": "caller_ports",
        "receipt": "awaiting",
    }
    event = {"state": "candidate", "kind": "caller_ports", "position": position, "sibling_notices": 0}
    reviews = [{"state": "tools"}, {"state": "tools", "candidate": event}]
    receipts = [None, latest]
    if not pause:
        reviews.append({"state": "answer"})
        receipts.append({**latest, "receipt": "nonempty"})
    shared = {
        "cases": 1,
        "worker_calls": 3,
        "backend_calls": 2 if pause else 3,
        "approvals": int(pause),
        "completions": 2 if pause else 3,
    }
    before = {**shared, "changed": 0, "missed": int(not pause)}
    after = {**shared, "changed": 1, "correct": int(not pause)}
    history = [
        {"role": "assistant"},
        {"role": "tool"},
        {"tool_calls": [{"id": "service", "params": {"value": 1}}, {"id": "slice"}]},
        {"role": "tool", "tool_call_id": "service", "content": "verified"},
    ]
    orig = Box(reviews=reviews, receipts=[None] * len(reviews), history=history)
    selected = deepcopy(orig)
    selected.receipts = receipts
    return before, after, orig, selected


@pytest.mark.parametrize("pause", [False, True])
@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "worker",
        "backend",
        "approval",
        "counts",
        "decision",
        "old",
        "position",
        "issued",
        "other",
        "reply",
        "wrong",
        "early",
        "original",
        "adopted",
    ],
)
def test_pair_evidence_must_agree(pause, position, case):
    before, after, orig, selected = _pair(pause, position)
    if case == "worker":
        after["worker_calls"] += 1
    if case == "backend":
        after["backend_calls"] += 1
    if case == "approval":
        after["approvals"] = 1 - int(pause)
    if case == "counts":
        after["completions"] -= 1
    if case == "decision":
        selected.reviews[1]["candidate"]["kind"] = "quote_log"
    if case == "old":
        orig.history[0]["content"] = "changed"
    if case == "position":
        selected.receipts[1]["position"] = 3 - position
    if case == "issued":
        selected.receipts[1]["issued"] = position
    if case == "other":
        selected.history[2]["tool_calls"][0]["params"]["value"] = True
    if case == "reply":
        selected.history[3]["content"] = "other receipt"
    if case == "wrong":
        selected.receipts[-1]["receipt"] = "nonempty" if pause else "unverified"
    if case == "early":
        selected.receipts[0] = selected.receipts[1]
    if case == "original":
        orig.receipts[1] = selected.receipts[1]
    if case == "adopted":
        after["changed"] = 0
    if case != "ok":
        with pytest.raises(ValueError):
            lab._compare(before, after, orig, selected, position, pause)
    else:
        stats = lab._compare(before, after, orig, selected, position, pause)
        assert stats["pending_approval"] == int(pause)
        assert stats["corrected_resolved"] == stats["nonempty_receipt"] == int(not pause)


@pytest.mark.parametrize("exists", [True, False])
def test_no_overwrite_or_diagnostic_leak(tmp_path, monkeypatch, capsys, exists):
    def broken(*args):
        if exists:
            pytest.fail("pre-existing target")
        raise RuntimeError("private")

    monkeypatch.setattr(lab, "reproduce", broken)
    output = tmp_path / "report.json"
    if exists:
        output.write_bytes(b"ok")
    with pytest.raises(SystemExit) as exc:
        lab.main(
            ["--source", "s", "--logs-source", "l", "--cache-source", "c", "--jq", "j", "--out", str(output)]
        )
    streams = capsys.readouterr()
    assert exc.value.code == 2 and not streams.out and "private" not in streams.err
    assert (output.read_bytes() == b"ok") if exists else not output.exists()
