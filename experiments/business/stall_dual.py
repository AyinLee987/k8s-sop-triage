"""R447. A synchronized two-container pause with independently timed releases."""

import time
from concurrent.futures import ThreadPoolExecutor
from random import Random

PILOT = "HBAbaDE"
SEED = 202701447
PLAN = {
    "H": {},
    "A": {"A": 240},
    "a": {"A": 520},
    "B": {"B": 240},
    "b": {"B": 520},
    "D": {"A": 240, "B": 520},
    "E": {"A": 520, "B": 240},
}


def schedule():
    rng = Random(SEED)
    return "".join(arm * 3 for _ in range(4) for arm in rng.sample(PILOT, len(PILOT)))


FORMAL = schedule()


def control(i, arm, targets, state, docker, reply, expect):
    """The host controls timing and verifies identity, not the guest."""
    active = PLAN[arm]
    start = time.perf_counter_ns()

    def now():
        return time.perf_counter_ns() - start

    def pause(name):
        cid = targets[name]
        if docker("pause", cid, timeout=8).decode().strip() != cid or not state(cid):
            raise RuntimeError("no pause confirmation")
        return now()

    def resume(name):
        cid = targets[name]
        if docker("unpause", cid, timeout=8).decode().strip() != cid:
            raise RuntimeError("unexpected target on release")

    released = {}
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            verified = dict(zip(active, pool.map(pause, active), strict=True))
        ready = now()
        reply("OK", i)
        expect("SENT", i)
        sent = now()
        for name, ms in sorted(active.items(), key=lambda pair: pair[1]):
            deadline = sent + ms * 1_000_000
            while (delay := deadline - now()) > 0:
                time.sleep(delay / 1e9)
            begin = now()
            resume(name)
            released[name] = [begin, now()]
    finally:
        for name in active:
            if name not in released and state(targets[name]):
                resume(name)
    end = now()
    reply("DONE", i)
    if any(state(targets[name]) for name in active):
        raise RuntimeError("target has not resumed")
    return {
        "arm": arm,
        "seq": i,
        "verified": verified,
        "ready": ready,
        "sent": sent,
        "release": released,
        "end": end,
    }
