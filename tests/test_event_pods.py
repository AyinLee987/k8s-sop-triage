import json

import pytest

from scripts.event_pods import earliest, export
from triage.event_pods import Join

NS = "boutique"


def row(kind="Event", name="a", uid="x", reason="Killing"):
    obj = {"name": name, "uid": uid, "namespace": NS, "kind": "Pod"}
    return {"kind": kind, "metadata": obj, "involvedObject": obj, "reason": reason}


def test_event_first_replaces_page_and_checks_identities():
    join = Join(NS)
    join.feed(1, ["events"], [row(name="orphan")])
    join.feed(2, ["events"], [row(), row(uid="y"), row(name="b", reason="Scheduled")])
    shot = join.feed(3, ["pods"], [row("Pod", uid="z")])
    assert shot.issued == 3
    a, b = shot.names
    assert a.name == "a" and a.uids == 3 and a.killed and not a.absent
    assert b.absent and not b.killed
    assert join.feed(4, ["pods"], [row("Pod", name="b")]) is None


def test_success_after_table_and_refresh():
    join = Join(NS)
    join.feed(1, ["pods"], [row("Pod", name="b")])
    join.feed(2, ["logs", "a"])
    join.feed(3, ["pods"], [row("Pod", name="b")])
    join.feed(4, ["logs", "c", "container"])
    shot = join.feed(5, ["events"], [row(), row(name="c"), row(name="d", uid="")])
    a, c = shot.names
    assert a.absent and c.success == 4 and not c.absent
    assert "name" not in str(export(shot))


def test_scope_and_chronology():
    join = Join(NS)
    bad = row()
    bad["metadata"]["namespace"] = "other"
    with pytest.raises(ValueError):
        join.feed(1, ["events"], [bad])
    with pytest.raises(ValueError):
        join.feed(1, ["pods"], [row("Pod")])
    with pytest.raises(ValueError):
        join.feed(2, ["pods"], [row("Pod"), row("Pod")])
    event = row()
    event["involvedObject"] = {**event["involvedObject"], "namespace": "other"}
    join.feed(3, ["events"], [event])
    assert join.feed(4, ["pods"], [row("Pod")]).names == ()


def test_filtered_failure_and_future_are_not_used():
    def deliver(n, cmd, data, **kw):
        return (
            {"n": n},
            {"command": [cmd]},
            {"data": data, "args": {"command": cmd, **kw}},
        )

    prefix = [
        deliver(1, "pods", json.dumps(row("Pod")), filter="subset"),
        deliver(2, "events", json.dumps(row())),
        deliver(3, "pods", "(no rows)"),
        ({"n": 4}, {"command": ["pods"]}, None),
    ]
    assert earliest(prefix) is None

    def guarded():
        yield from prefix
        yield deliver(5, "pods", json.dumps(row("Pod", name="b")))
        raise AssertionError("read the next lookup")

    snap = earliest(guarded())
    assert snap.issued == 5 and snap.names[0].absent
