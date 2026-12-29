"""R153. Different schedules of eight rejected requests can leave the same public log."""

import json

import pytest

from scripts import incident_client_gaps as gaps
from scripts.incident_events import compact, verify


def _read(i, args, failed):
    item = {
        "type": "mcp_tool_call",
        "id": f"read-{i}",
        "server": "oncall",
        "tool": "inspect",
        "arguments": args,
    }
    result = {
        "content": [{"type": "text", "text": "Read unavailable" if failed else "ok"}],
        "isError": failed,
    }
    return (
        {"type": "item.started", "item": {**item, "status": "in_progress"}},
        {
            "type": "item.completed",
            "item": {**item, "status": "completed", "result": result},
        },
    )


def _schedule(parallel, *, extra=True, failed=True):
    calls = []
    for i in range(8):
        args = {"command": f"logs synthetic-{i}"}
        if extra:
            args["key"] = f"unpublished-{i}"
        calls.append(_read(i, args, failed))
    middle = [
        e for group in (zip(*calls, strict=True) if parallel else calls) for e in group
    ]
    wrapper = {
        "type": "tool_call",
        "id": "outer",
        "tool": "exec",
        "namespace": "functions",
    }
    events = [
        {"type": "item.started", "item": {**wrapper, "status": "in_progress"}},
        *_read("before", {"command": "pods"}, False),
        *middle,
        *_read("after", {"command": "services"}, False),
        {"type": "item.completed", "item": {**wrapper, "status": "completed"}},
        {"type": "turn.completed"},
    ]
    return events


def _project(events):
    return compact(b"\n".join(json.dumps(e).encode() for e in events))


def _overlap(events):
    """Count overlapping pairs and starts after the first observed rejection."""
    pending = set()
    overlaps = after = 0
    rejected = False
    for event in events:
        item = event.get("item", {})
        if "key" not in item.get("arguments", {}):
            continue
        if event["type"] == "item.started":
            overlaps += len(pending)
            after += rejected
            pending.add(item["id"])
        else:
            assert item["result"]["isError"]
            rejected = True
            pending.remove(item["id"])
    assert not pending
    return overlaps, after


def test_undeclared_key_hides_overlap_but_preserves_controls_and_tick_gap():
    parallel, serial = _schedule(True), _schedule(False)
    assert _overlap(parallel) == (28, 0)
    assert _overlap(serial) == (0, 7)
    public = _project(parallel)
    assert public == _project(serial)
    assert public["issues"] == ["invalid_event"]
    calls = public["calls"]
    assert [r["arguments"] for r in calls] == [
        {"command": "pods"},
        {"command": "services"},
    ]
    assert all(r["ok"] and r["batch"] == 1 for r in calls)
    seen = {r[k] for r in calls for k in ("start", "end")}
    assert set(range(1, 21)) - seen == set(range(3, 19))
    for marker in ('"key"', "unpublished-", "logs synthetic-", "Read unavailable"):
        assert marker not in json.dumps(public)


@pytest.mark.parametrize("failed", [True, False])
def test_declared_arguments_keep_both_schedules_even_for_failed_replies(failed):
    parallel, serial = [
        _project(_schedule(mode, extra=False, failed=failed)) for mode in (True, False)
    ]
    for public in (parallel, serial):
        assert public["issues"] == []
        assert len(public["calls"]) == 10
        assert all(r["batch"] == 1 for r in public["calls"])
        assert all(r["ok"] is not failed for r in public["calls"][1:-1])
    a, b = parallel["calls"], serial["calls"]
    assert [(r["start"], r["end"]) for r in a[1:-1]] == [
        (3 + i, 11 + i) for i in range(8)
    ]
    assert [(r["start"], r["end"]) for r in b[1:-1]] == [
        (3 + 2 * i, 4 + 2 * i) for i in range(8)
    ]
    reordered = [a[0], *reversed(a[1:-1]), a[-1]]
    assert verify(parallel, reordered) == []
    assert verify(serial, reordered) == ["receipt_mismatch"]


def ledger():
    retained = _project(_schedule(True))
    full = _project(_schedule(True, extra=False))
    return retained, [{**c, "issued": i} for i, c in enumerate(full["calls"], 1)]


def test_successes_reconcile_even_when_failure_boundaries_are_lost():
    retained, rows = ledger()
    original = json.dumps([retained, rows])
    summary = gaps.reconcile(retained, rows)
    assert summary["matches"] == [[1, 1, 1, 2], [10, 1, 19, 20]]
    assert summary["rejected"] == list(range(2, 10))
    assert "receipt_count" in summary["all_errors"]
    assert summary["missing_before_last"] == 16
    assert summary["projection"] == "unique"
    assert json.dumps([retained, rows]) == original


def test_unchanged_but_repeated_signature_is_not_unique():
    retained, rows = ledger()
    for row in (retained["calls"][-1], rows[-1]):
        row["arguments"] = rows[0]["arguments"]
    audit = gaps.reconcile(retained, rows)
    assert audit["projection"] == "nonunique"
    assert not audit["matches"]


@pytest.mark.parametrize(
    "fault", ["order", "status", "response", "argument", "batch", "duplicate", "lost"]
)
def test_no_silent_reassignment_on_damage(fault):
    retained, rows = ledger()
    a, b = retained["calls"]
    if fault == "order":
        rows[0], rows[-1] = {**rows[-1], "issued": 1}, {**rows[0], "issued": 10}
    elif fault == "status":
        a["ok"] = False
    elif fault == "response":
        b["sha256"] = "a" * 64
    elif fault == "argument":
        a["arguments"]["command"] = "other"
    elif fault == "batch":
        a["batch"] = 2
    elif fault == "duplicate":
        b["start"] = a["end"]
    else:
        retained["calls"].pop()
    result = gaps.reconcile(retained, rows)
    assert result["projection"] == "unverified" and not result["matches"]


@pytest.mark.parametrize("patch", [{"issued": True}, {"issued": 3}, {"ok": 1}])
def test_refuse_ambiguous_server_ids_or_states(patch):
    retained, rows = ledger()
    rows[0].update(patch)
    with pytest.raises(ValueError):
        gaps.reconcile(retained, rows)
