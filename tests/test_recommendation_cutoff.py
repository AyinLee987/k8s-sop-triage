import threading
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from types import SimpleNamespace

import pytest

from experiments.business import recommendation_queue as q

PAIR = SimpleNamespace(local=160, middle=65)


@pytest.mark.parametrize("group", ["barrier", "reset"])
@pytest.mark.parametrize("first", ["local", "middle"])
def test_both_markers_must_be_acknowledged_even_in_reverse(group, first):
    plan = q.Plan(group)
    relays = {side: plan.relay(0, side) for side in q.SIDES}
    for r in relays.values():
        r.pending = Queue()
    plan.begin(PAIR)
    second = next(k for k in q.SIDES if k != first)
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(plan.finish, PAIR)
        signals = {k: r.pending.get(timeout=1) for k, r in relays.items()}
        assert all(
            r.delay == (0 if group == "reset" else getattr(PAIR, k))
            for k, r in relays.items()
        )
        signals[first].set()
        assert not job.done()
        signals[second].set()
        job.result(timeout=2)
    plan.begin(PAIR)
    assert all(r.delay == getattr(PAIR, k) for k, r in relays.items())


@pytest.mark.parametrize(
    ("group", "after", "delay"),
    [("barrier", False, 160), ("reset", False, 0), ("reset", True, 65)],
)
def test_received_before_marker_but_enqueued_after(group, after, delay):
    plan = q.Plan(group)
    hop = plan.relay(0, "local")
    plan.begin(PAIR)
    seen, release = threading.Event(), threading.Event()

    def hold(chunk):
        seen.set()
        assert release.wait(2)

    hop.marks.feed = hold

    def receive(n):
        hop.closing.set()  # stop after the single test chunk
        return bytes(17)

    queue = Queue()
    with ThreadPoolExecutor(2) as pool:
        reader = pool.submit(hop.read, SimpleNamespace(recv=receive), "down", queue)
        assert seen.wait(1)
        finish = pool.submit(plan.finish, PAIR)
        mark = queue.get(timeout=1)
        mark.set()
        finish.result(timeout=1)
        if after:
            plan.begin(SimpleNamespace(local=65))
        release.set()
        reader.result(timeout=1)
    row, _ = queue.get(timeout=1)
    assert row[1] == int(after) and row[4] - row[2] == 1000 * delay
    assert plan.cuts[0]["local"] == 0


def test_queue_empty_during_wait_and_in_flight_write_is_not_finished():
    plan = q.Plan("reset")
    hop = plan.relay(0, "local")
    plan.begin(PAIR)
    enqueued, started, release, wrote, done = [threading.Event() for _ in range(5)]

    def wait(_):
        started.set()
        assert release.wait(2)

    def send(_):
        wrote.set()
        assert done.wait(2)

    class SignalQueue(Queue):
        def put(self, obj, *args, **kwargs):
            super().put(obj, *args, **kwargs)
            if isinstance(obj, threading.Event):
                enqueued.set()

    hop.pending = SignalQueue()
    hop.closing.wait = wait
    when = q._now()
    row = [1, 0, when, when, when + 160_000]
    hop.blocks.append(row)
    hop.pending.put((row, b"x"))
    with ThreadPoolExecutor(2) as pool:
        writer = pool.submit(hop.write, SimpleNamespace(sendall=send), hop.pending)
        assert started.wait(1) and hop.pending.empty()
        finish = pool.submit(plan.finish, PAIR)
        assert enqueued.wait(1)
        assert not finish.done() and row[4] == when + 160_000 and hop.delay == 0
        release.set()
        assert wrote.wait(1) and not finish.done()
        done.set()
        finish.result(timeout=1)
        hop.pending.put(None)
        writer.result(timeout=1)
    assert len(row) == 8 and plan.cuts[0]["local"] == 1


def test_published_runs_and_policy_exposure():
    from experiments.business import recommendation_cutoff as c

    results = c.replay(c.SAMPLES)
    assert [r["policy"] for r in results] == list(c.ORDER)
    assert [r["arrivals_after_marker"] for r in results] == [12, 5, 12, 8]
    for r in results:
        assert r["overlap"] == 64 and r["gray_retained"] == 8
        assert not r["across_batches"] and not r["extra"] and not r["incorrect"]
        assert not r["missing"] and not r["after_marker_on_delayed_side"]


def test_reject_marker_before_target_or_lost_cut():
    import json

    from experiments.business import recommendation_cutoff as c

    sample = json.loads(c.SAMPLES.read_bytes().splitlines()[1])
    sample["plan"]["cuts"][2]["local"] = 1
    with pytest.raises(ValueError):
        c.diagnostics(sample)
    del sample["plan"]["cuts"]
    with pytest.raises(ValueError):
        c.diagnostics(sample)
