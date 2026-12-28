"""Measure old-policy delays in two local ordered relay queues. No payloads in output."""

from __future__ import annotations

import argparse
import itertools
import json
import threading
import time
from pathlib import Path

from . import recommendation_multiplex as rig
from .recommendation_loopback import _now
from .recommendation_multiplex import check

SIDES = ("local", "middle")
CONTROLS = {2, 4, 6, 8}
GROUPS = ("original", "barrier", "pause")
SAMPLES = Path(__file__).with_name("recommendation_queue_sample.jsonl")


class FrameMarks:
    """Store the exclusive end offset of each fully received server frame."""

    def __init__(self):
        self.end = 0
        self.header = bytearray()
        self.remaining = 0
        self.frames = []

    def feed(self, chunk):
        pos = 0
        while pos < len(chunk):
            if len(self.header) < 9:
                n = min(9 - len(self.header), len(chunk) - pos)
                self.header.extend(chunk[pos : pos + n])
                self.end += n
                pos += n
                if len(self.header) < 9:
                    break
                self.remaining = int.from_bytes(self.header[:3], "big")
            n = min(len(chunk) - pos, self.remaining)
            pos += n
            self.end += n
            self.remaining -= n
            if not self.remaining:
                kind, flags = self.header[3:5]
                stream = int.from_bytes(self.header[5:9], "big") & 0x7FFFFFFF
                self.frames.append([self.end, kind, flags, stream])
                self.header.clear()


class LoggedRelay(rig.Relay):
    def __init__(self, port, lock):
        super().__init__(port)
        self.lock = lock
        self.marks = FrameMarks()
        self.batch = None
        self.pending = None
        self.blocks = []

    def read(self, sock, side, q):
        if side == "up":
            return super().read(sock, side, q)
        self.pending = q
        try:
            while not self.closing.is_set():
                chunk = sock.recv(65536)
                arrived = _now()
                if not chunk:
                    raise ConnectionError("unexpected end of test channel")
                self.marks.feed(chunk)
                with self.lock:
                    check(self.batch is not None)
                    row = [
                        self.marks.end,
                        self.batch,
                        arrived,
                        _now(),
                        arrived + 1000 * self.delay,
                    ]
                    self.blocks.append(row)
                    q.put((row, chunk))
        finally:
            q.put(None)

    def write(self, sock, q):
        while (item := q.get()) is not None:
            if isinstance(item, threading.Event):
                item.set()
                continue
            if len(item) == 3:
                # Unmodified request direction of the base class.
                sock.sendall(item[2])
                continue
            row, chunk = item
            row.append(_now())
            if row[4] > row[2]:
                self.closing.wait(max(0, row[4] - _now()) / 1e6)
            if self.closing.is_set():
                return
            row.append(_now())
            sock.sendall(chunk)
            row.append(_now())

    def marker(self):
        ack = threading.Event()
        self.pending.put(ack)
        return ack


class Plan:
    def __init__(self, group, reference=None):
        check(group in (*GROUPS, "reset"))
        check((group == "pause") == bool(reference))
        self.lock = threading.Lock()
        self.hops = {}
        self.group = group
        self.reference = reference
        self.timeline = []
        self.cuts = []

    def relay(self, port, side):
        check(side in SIDES and side not in self.hops)
        self.hops[side] = LoggedRelay(port, self.lock)
        return self.hops[side]

    def begin(self, pair):
        with self.lock:
            self.timeline.append([_now()])
            for key, h in self.hops.items():
                h.delay = getattr(pair, key)
                h.batch = len(self.timeline) - 1

    def finish(self, pair):
        frame = self.timeline[-1]
        with self.lock:
            frame.append(_now())
            if self.group in ("barrier", "reset"):
                self.cuts.append({k: len(h.blocks) for k, h in self.hops.items()})
                if self.group == "reset":
                    # A previous reader may have received bytes before this
                    # boundary. Only the locked enqueue selects their policy.
                    for h in self.hops.values():
                        h.delay = 0
            signals = (
                [h.marker() for h in self.hops.values()]
                if self.group in ("barrier", "reset")
                else []
            )
        if self.group == "pause":
            ref = self.reference[len(self.timeline) - 1]
            time.sleep((ref[2] - ref[1]) / 1e6)
        for signal in signals:
            check(signal.wait(2))
        frame.append(_now())

    def summary(self):
        return {
            "group": self.group,
            **({"cuts": self.cuts} if self.cuts else {}),
            "timeline": self.timeline,
            "hops": {
                k: {"frames": h.marks.frames, "blocks": h.blocks}
                for k, h in self.hops.items()
            },
        }


def collect(source, out, group, reference=None):
    out.mkdir(exist_ok=False, parents=True)
    plan = Plan(group, reference)
    target = out / "calls.jsonl"
    try:
        rig.run(source, target, audit=plan)
    finally:
        with (out / "queue.json").open("x", encoding="utf8") as fp:
            json.dump(plan.summary(), fp, separators=(",", ":"))


def trailers(frames):
    last = 0
    ending = None
    out = {}
    for end, kind, flags, sid in frames:
        check(end >= last + 9)
        last = end
        if ending is not None:
            check(kind == 9 and sid == ending)
            if flags & 4:
                check(sid not in out)
                out[sid] = end
                ending = None
        elif kind == 1 and flags & 1:
            check(sid not in out and sid % 2 == 1)
            if flags & 4:
                out[sid] = end
            else:
                ending = sid
    check(ending is None)
    return out


def in_block(frames, start, stop):
    """Only accept fully framed control-only bytes; never infer from the last frame alone."""
    included = []
    left = 0
    for right, kind, flags, _ in frames:
        if left < stop and start < right:
            if not (start <= left and right <= stop and kind in CONTROLS):
                return []
            included.append((kind, flags))
        left = right
        if left >= stop:
            break
    return included if left == stop else []


def waits(blocks, frames, timeline, side, rows, *, cuts=None, reset=False):
    end_for = trailers(frames)
    attached = {}
    left = 0
    finished = 0
    timings = []
    after = 0
    for index, r in enumerate(blocks):
        check(len(r) == 8)
        end, batch, at, entered, due, taken, sent, done = r
        check(0 <= batch < len(rows))
        begin, marker, _resume = timeline[batch]
        until = timeline[batch + 1][0] if batch + 1 < len(timeline) else float("inf")
        check(
            begin <= entered <= until
            and at <= entered <= taken <= sent <= done
            and taken >= finished
            and end > left
        )
        planned = rig.settings(rows[batch]["mode"])[2 if side == "local" else 3]
        if cuts is not None:
            before = index < cuts[batch][side]
            if before:
                check(entered <= marker and done <= _resume)
            else:
                check(entered >= marker)
                if reset:
                    planned = 0
        check(at + 1000 * planned == due)
        check(sent + 5 >= due)
        finished = done
        if entered > marker:
            after += 1
        ids = [sid for sid, pos in end_for.items() if left < pos <= end]
        types = in_block(frames, left, end)
        timings.append((types, r))
        for sid in ids:
            check(sid not in attached)
            attached[sid] = index
        left = end
    check(set(attached) == {f["stream"] for row in rows for f in row["flows"]})
    impacts = []
    chained = []
    for batch, row in enumerate(rows):
        calls = {c["stream"]: c["client"] for c in row["clients"]}
        for f in row["flows"]:
            sid = f["stream"]
            idx = attached[sid]
            _, recipient = timings[idx]
            end, policy, at, entered, due, taken, sent, done = recipient
            _n0, n1, _f0, f1 = f["stamps"]
            _a, b, _ = calls[sid]
            lo, hi = (n1, b) if side == "local" else (f1, n1)
            check(lo <= at <= sent <= hi and policy == batch)
            if cuts is not None:
                check(idx < cuts[batch][side])
            candidates = []
            intervals = []
            for j, (types, prior) in enumerate(timings[:idx]):
                _, prior_policy, _, _, until, pop, send, complete = prior
                floor = until - max(entered, due)
                if not types or prior_policy >= policy or floor <= 0:
                    continue
                begin = max(entered, due, pop)
                stop = min(until, send, taken)
                if stop > begin:
                    intervals.append((j, begin, stop))
                if not (pop <= entered < until <= send <= complete <= taken):
                    continue
                candidates.append((floor, j, types, prior_policy))
            # On one FIFO the windows from actual dequeue to due never
            # overlap. Keep the predeclared in-progress criterion separate.
            if len(intervals) > 1:
                contiguous = all(
                    a[0] + 1 == b[0] for a, b in itertools.pairwise(intervals)
                )
                check(all(a[2] <= b[1] for a, b in itertools.pairwise(intervals)))
                chained.append(
                    {
                        "target": batch,
                        "stream": sid,
                        "side": side,
                        "contiguous": contiguous,
                        "trailer": idx,
                        "windows": intervals,
                        "total_us": sum(y - x for _, x, y in intervals),
                    }
                )
            if candidates:
                floor, j, types, source = max(candidates)
                check(floor <= hi - lo)
                impacts.append(
                    {
                        "side": side,
                        "source": source,
                        "target": batch,
                        "block": j,
                        "trailer": idx,
                        "stream": sid,
                        "controls": types,
                        "minimum_us": floor,
                        "measured_us": hi - lo,
                        "wake_us": timings[j][1][6] - timings[j][1][4],
                        "write_us": timings[j][1][7] - timings[j][1][6],
                    }
                )
    return impacts, after, chained


def verify(archive):
    from . import recommendation_route_eval as ev

    plan, rows = archive["plan"], archive["rows"]
    check(plan["group"] in (*GROUPS, "reset") and len(plan["timeline"]) == len(rows))
    cuts = plan.get("cuts")
    if plan["group"] == "reset":
        check(cuts is not None)
    if cuts is not None:
        check(len(cuts) == len(rows) and plan["group"] in ("reset", "barrier"))
        for side in SIDES:
            sizes = [c[side] for c in cuts]
            check(
                all(type(v) is int for v in sizes)
                and sizes == sorted(set(sizes))
                and 0 < sizes[0] <= sizes[-1] <= len(plan["hops"][side]["blocks"])
            )
    for i, (start, marker, end) in enumerate(plan["timeline"]):
        if i:
            check(plan["timeline"][i - 1][-1] <= start)
        check(start <= marker <= end)
        for c in rows[i]["clients"]:
            check(start <= c["client"][0] <= c["client"][-1] <= marker)
    scored = ev.measure(rows, 1, "NF", "compatible")
    impacts = []
    chained = []
    late = 0
    for side in SIDES:
        h = plan["hops"][side]
        found, count, extra = waits(
            h["blocks"],
            h["frames"],
            plan["timeline"],
            side,
            rows,
            cuts=cuts,
            reset=plan["group"] == "reset",
        )
        impacts.extend(found)
        chained.extend(extra)
        late += count
    relevant = [i for i in impacts if i["minimum_us"] >= 40_000]
    costs = [row[2] - row[1] for row in plan["timeline"]]
    return {
        "group": plan["group"],
        "all_blocks_after_marker": late,
        "blocked_batches": len({i["target"] for i in impacts}),
        "at_least_40ms": len({i["target"] for i in relevant}),
        "mismatch": [s["id"] for s in scored if s["predicted"] != s["expected"]],
        "overlap": sum(s["overlap"] for s in scored),
        "total_wait_us": sum(costs),
        "peak_wait_us": max(costs),
        "chained": chained,
        "effects": impacts,
    }


def read(folder):
    from . import recommendation_route_eval as ev

    return {
        "plan": json.loads((folder / "queue.json").read_bytes()),
        "rows": ev.load(folder / "calls.jsonl"),
    }


def trial_set(source, out):
    initial = None
    for g in GROUPS:
        collect(source, out / g, g, initial if g == "pause" else None)
        data = read(out / g)
        stats = verify(data)
        if g == "original" and not stats["effects"]:
            break
        if g == "barrier":
            initial = data["plan"]["timeline"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--sample", type=Path, default=SAMPLES)
    opts = parser.parse_args()
    if opts.collect:
        if not opts.source or opts.collect.exists():
            parser.error("please supply --source and a fresh output location")
        trial_set(opts.source, opts.collect)
        data = [read(opts.collect / g) for g in GROUPS if (opts.collect / g).exists()]
    else:
        data = [json.loads(line) for line in opts.sample.read_bytes().splitlines()]
        check([a["plan"]["group"] for a in data] == list(GROUPS))
    for group in data:
        print(json.dumps(verify(group)))


if __name__ == "__main__":
    main()
