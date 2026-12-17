"""No new prompts or requests. Check the host hook and the separate JSONL mode."""

import json
from copy import deepcopy
from io import BytesIO

import pytest
from test_cart_stream import _ARGS, _plain
from test_decision_correction import _feed
from test_decision_observer import _inspect, _new
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import BAD_IP, IP, query
from test_monitor_scope_cli import _child, _line
from test_table_columns import _service
from test_tool_coach_query import _prefix

from scripts import decision_pair_stream as lab
from scripts import decision_stream
from triage import decision_correction, decision_pair


def _history(*batches):
    data = _prefix(*batches)
    start = next(i for i, m in enumerate(data) if m["role"] == "assistant")
    return data[start:]


def _two():
    return _history([_service(), query(IP, err=BAD_IP)], [query(SECOND)])


def test_recompute_at_batch_end_without_altering_choice_or_next_batch():
    data = _two()
    data[1:3] = data[1:3][::-1]
    guard = _new()
    assert guard.paired_issues(data[:3], compacted=False) is None
    assert not _feed(guard, [], data[0])[0]
    data[0]["token_count"] = 17
    assert guard.paired_issues(data[:2], compacted=False) is None
    before = deepcopy(guard.latest)
    note = guard.paired_issues(data[:3], compacted=False)
    assert note == decision_pair.inspect(data[:3]) and len(note["matches"]) == 2
    note["matches"].clear()
    assert guard.paired_issues(data[:3], compacted=False) == decision_pair.inspect(data[:3])
    assert guard.latest == before
    assert not _feed(guard, data[:3], data[3])[0]
    assert guard.paired_issues(data, compacted=False) is None
    assert guard.paired_issues(data[:3], compacted=False) is None
    assert guard.active and guard.observed == 2


@pytest.mark.parametrize(
    "problem", ["pending", "signed", "paused", "compacted", "unknown", "changed", "history", "error", "turn"]
)
def test_fail_closed_without_influencing_the_stream(problem, monkeypatch):
    data = _two()
    guard = _new(**({"tool_decisions": []} if problem == "paused" else {}))
    if problem == "signed":
        msg = _plain(data[0])
        msg.thought_signature = "private"
        _inspect(guard, msg)
    else:
        _feed(guard, [], data[0])
    if problem == "pending":
        _inspect(guard, _plain(data[3]))
    if problem == "changed":
        data[0]["tool_calls"][0]["function"]["arguments"] += " "
    if problem == "history":
        data[1]["tool_call_id"] = "private"
    if problem == "error":
        monkeypatch.setattr(decision_pair, "inspect", lambda _: 1 / 0)
    if problem == "turn":
        monkeypatch.setattr(decision_pair, "inspect", lambda _: {"through_turn": 9, "matches": [{}]})
    compacted = None if problem == "unknown" else problem == "compacted"
    state = deepcopy(vars(guard))
    assert guard.paired_issues(data[:3], compacted=compacted) is None
    assert vars(guard) == state


def test_cannot_attach_a_stale_error_to_the_replaced_tool_message():
    data = _history([_bad()], [query(SECOND, err=BAD_IP)])
    guard = decision_correction.FieldCorrection([], policy="fields", **_ARGS)
    assert not _feed(guard, [], data[0])[0]
    assert guard.paired_issues(data[:2], compacted=False)
    changed, wire = _feed(guard, data[:2], data[2])
    assert changed and guard.adopted
    assert decision_pair.inspect(data)["matches"]
    assert guard.paired_issues(data, compacted=False) is None
    data[2] = wire
    assert guard.paired_issues(data, compacted=False) is None


def test_completed_batches_are_independent(tmp_path):
    data = _two()
    cases = [data[:3], data[:2], data, data[:1], data[:3]]
    out = _child(tmp_path, ["--jsonl", "--paired-issues"], b"".join(map(_line, cases)))
    assert out.returncode == 0 and not out.stderr
    packets = [json.loads(r) for r in out.stdout.splitlines()]
    assert packets == [
        {"sequence": i, "review": decision_pair.inspect(case)} for i, case in enumerate(cases, 1)
    ]
    assert [len(p["review"].get("matches", ())) for p in packets] == [2, 0, 0, 0, 2]
    assert [p["review"]["state"] for p in packets] == ["reviewed", "invalid", "reviewed", "invalid", "reviewed"]
    for fragment in (b"metadata", b"private", b"boutique", b"Cannot index", b"arguments", b"addresses"):
        assert fragment not in out.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["--learn"],
        ["--stdin"],
        ["--jsonl", "--monitor-scope"],
        ["--jsonl", "--address-states"],
        ["--jsonl", "--json"],
        ["--jsonl", "--compare-replies"],
    ],
)
def test_public_mode_is_exclusive(tmp_path, args):
    out = _child(tmp_path, [*args, "--paired-issues"], _line(_two()))
    assert out.returncode == 2 and not out.stdout


@pytest.mark.parametrize(
    "opts",
    [{"paired_issues": x} for x in [1, None, "yes", []]]
    + [{"paired_issues": True, "monitor_scope": True}, {"paired_issues": True, "address_states": True}],
)
def test_ambiguous_input_mode_is_rejected(opts):
    with pytest.raises(ValueError):
        decision_stream.serve(BytesIO(), BytesIO(), limit=20, **opts)


def test_audit_reads_a_whole_batch_before_asking_for_the_next_choice():
    data = _two()
    ready = []

    def history():
        yield from data[:3]
        assert ready == [1]
        yield from data[3:]

    for line, note in lab._scan(history()):
        ready.append(note["through_turn"])
        assert len(json.loads(line)) == (3 if len(ready) == 1 else 5)
    assert ready == [1, 2]
    with pytest.raises(ValueError):
        list(lab._scan(data[:-1]))
    stats = lab._session(data)
    assert stats["remaining_batches"] == stats["positive_batches"] == stats["before_last_batch"] == 1
    assert stats["specific"] == stats["equal"] == 2


@pytest.mark.parametrize("case", ["sequence", "support", "less", "extra", "stderr", "type"])
def test_no_partial_counts_on_unverified_transport(case, monkeypatch):
    from types import SimpleNamespace

    data = _two()
    packets = [{"sequence": i, "review": note} for i, (_, note) in enumerate(lab._scan(data), 1)]
    if case == "sequence":
        packets.reverse()
    elif case == "support":
        packets[0]["review"]["matches"][0]["support"] = "compatible"
    elif case == "less":
        packets.pop()
    elif case == "extra":
        packets[0]["review"]["advice"] = "private"
    elif case == "type":
        packets[0]["sequence"] = True
    fake = SimpleNamespace(stdout=b"".join(map(_line, packets)), stderr=b"private" if case == "stderr" else b"")
    monkeypatch.setattr(lab.subprocess, "run", lambda *a, **kw: fake)
    with pytest.raises(ValueError):
        lab._session(data)
