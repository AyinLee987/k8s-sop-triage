"""Offline protocol tests. The solver receives only a public ticket and the replies it requests."""
import io
import itertools
import json
import random

import pytest
from test_business_challenge import source

from experiments.business import timeline as t


def solve(ticket):
    """An adaptive, public-data-only witness that the tasks are answerable."""
    session, cutoff = ticket["session"], ticket["as_of"]
    ledger = (yield {"op": "ledger", "value": session})["matches"]
    charges = [e for e in ledger if e["tick"] <= cutoff]
    latest = charges[-1]
    paid = next(e for e in reversed(charges) if e["status"] == "OK")
    order = paid["request"]
    trace = (yield {"op": "trace", "value": order})["matches"]
    before, = [e for e in trace if e["method"] == "cartservice.GetCart"]
    clear = next((e for e in trace if e["method"] == "cartservice.EmptyCart"), None)
    history, = (yield {"op": "activity", "value": session})["matches"]
    events = [e for e in history["events"] if paid["tick"] < e["tick"] <= cutoff]
    last = next(e for e in reversed(events) if e["method"] == "cartservice.GetCart")
    references = {e["id"] for e in (latest, paid, before, last, history)}
    obj, mechanism = None, "insufficient_evidence"
    if not clear:
        report, = (yield {"op": "capture", "value": order})["matches"]
        if report["capture"] == "complete":
            obj, mechanism = "checkoutservice", "missing_call"
    else:
        references.add(clear["id"])
        failed = clear["status"] != "OK"
        ok_at = None
        if failed:
            report, = (yield {"op": "retries", "value": clear["id"]})["matches"]
            recovered = [r for r in report["attempts"] if r["tick"] <= cutoff and r["status"] == "OK"]
            if recovered:
                ok_at = recovered[-1]["tick"]
            else:
                obj, mechanism = "cartservice", "failed_write"
        else:
            report, = (yield {"op": "key", "value": clear["id"]})["matches"]
            if report["session"] != session:
                obj, mechanism = "checkoutservice", "wrong_key"
            else:
                ok_at = clear["tick"]
        if ok_at is not None:
            empty = next((e for e in events if e["tick"] > ok_at and e.get("lines") == 0), None)
            added = next((e for e in events if e["method"] == "cartservice.AddItem"), None)
            if last["lines"] == 0:
                mechanism = "retry_cleared" if failed else "healthy"
            elif empty and added and empty["tick"] < added["tick"] < last["tick"]:
                mechanism = "retry_then_readded" if failed else "readded"
                references.update([empty["id"], added["id"]])
            elif history["since"] <= ok_at:
                obj, mechanism = "cartservice", "ack_without_effect"
    references.add(report["id"])
    yield {"op": "submit", "object": obj, "mechanism": mechanism, "paid": order,
           "latest": latest["request"], "events": sorted(references)}


def drive(batch, name, attempts):
    """Run in process with the same JSONL interface as the command line."""
    stream = io.StringIO()

    class Pipe:
        solver = None

        def readline(self, size):
            message = json.loads(stream.getvalue().splitlines()[-1])
            if self.solver is None:
                self.solver = solve(message)
                request = next(self.solver)
            else:
                request = self.solver.send(message)
            return json.dumps(request) + "\n"

    t.play(batch, name, attempts, Pipe(), stream)
    assert json.loads(stream.getvalue().splitlines()[-1]) == {"received": True}


@pytest.fixture
def batch(tmp_path):
    out = tmp_path / "batch"
    assert t.build(source(tmp_path / "input"), out, 20261215) == 15
    return out


def test_solve_via_public_stream_only(batch, tmp_path):
    attempts = tmp_path / "answers"
    tasks = sorted((batch / "tasks").iterdir())
    for path in tasks:
        drive(batch, path.name, attempts)
    grade = t.score(batch, attempts)
    assert grade["joint"] == grade["valid"] == 15 and grade["queries"] == 60
    assert not grade["false_alarm"] and not grade["overclaim"]
    with pytest.raises(FileExistsError):
        drive(batch, tasks[0].name, attempts)


def test_anonymous_tickets_are_seeded_and_preserve_the_time_bound(batch, tmp_path):
    other = tmp_path / "again"
    t.build(source(tmp_path / "new"), other, 20261215)
    for path in batch.rglob("*.json"):
        assert path.read_bytes() == (other / path.relative_to(batch)).read_bytes()
    positions = set()
    declined = set()
    for folder in (batch / "tasks").iterdir():
        task, store = t.v1._load_scene(batch, folder.name)
        public = json.dumps([task, store])
        assert not any(x in public for x in ["design", "seed", "trace_gap", "window_gap", "sources", *t.v1.lab.CASES])
        ledger = store["ledger"][task["session"]]
        visible = [r for r in ledger if r["tick"] <= task["as_of"]]
        assert sum(r["status"] == "OK" for r in visible) >= 2
        assert any(r["status"] == "OK" and r["tick"] > task["as_of"] for r in ledger)
        positions.add(max(i for i, r in enumerate(visible) if r["status"] == "OK"))
        declined.add(visible[-1]["status"])
    assert len(positions) >= 2 and declined == {"Declined", "OK"}
    with pytest.raises(ValueError):
        t.v1._load_scene(batch, "../private/answers")


@pytest.mark.parametrize(("left", "right", "difference"), [
    (t.Case("B01", trace_gap=True), t.Case("B02", trace_gap=True), None),
    (t.Case("B00", readd=True, window_gap=True), t.Case("B04", window_gap=True), None),
    (t.Case("B02"), t.Case("B04"), "key"),
    (t.Case("B03"), t.Case("B03", retry="ack"), "retries"),
    (t.Case("B01"), t.Case("B01", trace_gap=True), "capture"),
    (t.Case("B00", readd=True), t.Case("B04"), "activity"),
])
def test_observational_pairs_use_only_the_necessary_channel(tmp_path, left, right, difference):
    flows = t.v1._sources(source(tmp_path / "lab"))
    for seed in range(10):
        a, first, key_a = t._scene(random.Random(seed), flows, left)
        b, second, key_b = t._scene(random.Random(seed), flows, right)
        assert a == b
        if difference:
            assert key_a["mechanism"] != key_b["mechanism"]
            assert first.pop(difference) != second.pop(difference)
        else:
            assert key_a["mechanism"] == key_b["mechanism"] == "insufficient_evidence"
            assert key_a["object"] == key_b["object"] is None
        assert t.v1._encode(first) == t.v1._encode(second)


def test_no_single_fixed_query_set_covers_all_witnesses(batch, tmp_path):
    required = []
    for folder in (batch / "tasks").iterdir():
        attempts = tmp_path / "answers"
        drive(batch, folder.name, attempts)
        path = attempts / f"{folder.name}.jsonl"
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        required.append({r["request"]["op"] for r in rows[:-1]})
        # Even with the exact answer, each of the four queries is necessary.
        for i in range(4):
            path.write_bytes(b"".join(t.v1._encode(row) for j, row in enumerate(rows) if j != i))
            grade = t.score(batch, attempts)["results"][folder.name]
            assert grade["mechanism"] and not grade["evidence"] and not grade["joint"]
    assert all(any(not tools.issubset(fixed) for tools in required)
               for fixed in itertools.combinations(t.METHODS, t.LIMIT))


def test_score_catches_wrong_order_false_alarms_overclaim_and_forged_observations(batch, tmp_path):
    attempts = tmp_path / "tries"
    for folder in (batch / "tasks").iterdir():
        drive(batch, folder.name, attempts)
        path = attempts / f"{folder.name}.jsonl"
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        answer = rows[-1]["request"]
        if answer["mechanism"] == "wrong_key":
            rows[0]["reply"]["matches"] = []
        elif answer["mechanism"] == "insufficient_evidence":
            answer.update(mechanism="missing_call", object="checkoutservice")
        elif answer["mechanism"] in t.NORMAL:
            answer.update(mechanism="failed_write", object="cartservice")
        else:
            answer["paid"] = rows[0]["reply"]["matches"][-1]["request"]
        path.write_bytes(b"".join(t.v1._encode(row) for row in rows))
    results = t.score(batch, attempts)
    assert results["overclaim"] == 4 and results["false_alarm"] == 4
    assert results["joint"] == 0 and results["valid"] == 14 and results["paid"] == 8


def test_invalid_queries_consume_the_budget_and_store_is_bound_to_the_ticket(batch, tmp_path):
    name = next((batch / "tasks").iterdir()).name
    attempts = tmp_path / "attempts"
    reply = io.StringIO()
    t.play(batch, name, attempts, io.StringIO('{"op":"trace","value":"*"}\n' * 6), reply)
    assert json.loads(reply.getvalue().splitlines()[-1]) == {"error": "query_limit"}
    results = t.score(batch, attempts)
    assert results["missing"] == 14 and results["queries"] == 4 and results["valid"] == 0
    (batch / "store" / f"{name}.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        t.score(batch, attempts)
