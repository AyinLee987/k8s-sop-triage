"""Offline checks for ITBench extraction. The mock tree contains decoys that cannot be fetched."""

import hashlib
import json
from copy import deepcopy

import pytest
from test_itbench_receipt_edges import _call, _reply, _turn, _user

from scripts import itbench_receipts as it


def _event(kind):
    return {"type": "event_msg", "payload": {"type": kind, "message": "sensitive detail"}}


def _sample():
    return [
        _user(),
        _turn(),
        _call("sensitive-id", '{"command":["sensitive request"]}'),
        _call("b"),
        _reply("b", 1),
        _reply("sensitive-id", 2),
        _turn(),
        _call("c"),
        _reply("c"),
        _event("agent_message"),
    ]


def test_duplicate_successor_count_and_no_text_in_report():
    events = _sample()
    result = it.scan(events)
    assert "sensitive" not in json.dumps(result)
    summary = result["counts"]
    assert summary["adjacent_already_issued"] == 1
    assert summary["next_zero"] == summary["later_agent_event"] == 2
    assert summary["extra_links"] == summary["distinct_next"] == 1
    assert summary["sessions_with_nonzero"] == summary["sessions"] == 1
    assert [row["receipt"] for row in result["positions"]] == [6, 5]


@pytest.mark.parametrize(
    "barrier", [_event("turn_aborted"), _event("task_complete"), {"type": "compacted", "payload": {}}]
)
def test_no_link_after_interrupt_or_without_a_user_segment(barrier):
    rows = it.scan(
        [
            _call("before"),
            _reply("before", 1),
            _user(),
            _turn(),
            _call("a"),
            _reply("a", 1),
            barrier,
            _turn(),
            _call("b"),
            _reply("b"),
            _event("agent_message"),
        ]
    )
    [item] = rows["positions"]
    assert item["state"] == "boundary" and item["issued"] == 2
    assert not rows["counts"].get("later_agent_event")
    assert rows["counts"]["invalid_order_or_segment"] == 2


def _install(monkeypatch):
    data = b"".join(json.dumps(r).encode() + b"\n" for r in _sample())
    oid = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
    tree = [
        {"path": f"{it.ROOT}/Scenario-{s}/{n}/session.jsonl", "size": len(data), "oid": oid, "type": "file"}
        for s in range(1, 36)
        for n in (1, 2, 3)
    ]
    tree.extend(
        {"path": it.ROOT + "/Scenario-1/1/" + d}
        for d in ("judge_output.json", "agent_output.json", "code.py", "../session.jsonl")
    )
    seen = []

    def download(url, limit):
        assert it.REV in url
        if url.endswith("?recursive=true"):
            return json.dumps(tree).encode()
        assert url.endswith("/session.jsonl") and limit == len(data)
        seen.append(url)
        return data

    monkeypatch.setattr(it, "_download", download)
    return tree, seen


@pytest.mark.parametrize("pilot,n", [(True, 3), (False, 105)])
def test_bounded_fetch_preserves_original_and_separate_counts(pilot, n, monkeypatch):
    _, seen = _install(monkeypatch)
    report = it.collect(pilot=pilot)
    assert report["sessions"] == len(seen) == len(set(seen)) == n
    assert report["groups"]["pilot"]["calls"] == 9
    if not pilot:
        assert report["groups"]["remaining"]["next_zero"] == 204
    assert "positions" not in str(report) and "sensitive" not in str(report)


@pytest.mark.parametrize("damage", ["size", "duplicate", "dropped", "hash", "wrong_revision"])
def test_no_partial_report_after_any_inventory_or_data_mismatch(monkeypatch, capsys, damage):
    tree, _ = _install(monkeypatch)
    if damage == "size":
        tree[0]["size"] = True
    elif damage == "duplicate":
        tree.append(deepcopy(tree[0]))
    elif damage == "dropped":
        del tree[0]
    elif damage == "hash":
        tree[0]["oid"] = "0" * 40
    else:
        tree[0]["path"] = tree[0]["path"].replace("Scenario-1/", "Scenario-01/")
    with pytest.raises(SystemExit) as exit_info:
        it.main(["--fetch", "pilot"])
    assert exit_info.value.code == 2
    out = capsys.readouterr()
    assert not out.out and "sensitive" not in out.err
