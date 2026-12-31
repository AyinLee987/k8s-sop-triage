"""R439. Separate waiting for Redis from execution recorded for the matched command."""

import json
from collections import Counter
from math import isfinite

from experiments.business import cart_stall as host
from scripts import cart_deadline_join as join

h = join.replay.h
DOC = join.replay.DOC.with_name("CART_STALL.json")
DIGEST = "14b367a17be8443dea9f4a3133052d6182bb6ace14932b49d3c3f72b4813db8c"
METHODS = ("execution", "round_trip", "ping", "agreement")
MEASUREMENTS = (
    "seq",
    "arm",
    "limit_ms",
    "code",
    "client_ms",
    "empty",
    "clean",
    "control_ms",
    "ack_ms",
    "round_ms",
    "ping_ms",
    "skew_ms",
    "drift_ns",
    "server_ms",
    "http",
    "redis_us",
)


def need(ok):
    if not ok:
        raise ValueError("incomplete stall observations")


def checked(r, c):
    returned, ready, sent, release, end = c["ns"]
    active = r["arm"] != "H"
    if (r["seq"], r["arm"], active) != (c["seq"], c["arm"], c["confirmed"]):
        return False
    if (returned is not None) != active or (active and not 0 <= returned <= ready):
        return False
    if not 0 <= ready <= sent <= release <= end or release - sent < 239_000_000:
        return False
    return measurements_ok(r)


def measurements_ok(r):
    if not (
        r["code"] == "OK"
        and r["empty"]
        and r["http"] == 200
        and r["clean"]
        and r["limit_ms"] == 3000
    ):
        return False
    for k in (
        "control_ms",
        "ack_ms",
        "round_ms",
        "ping_ms",
        "skew_ms",
        "drift_ns",
        "client_ms",
        "server_ms",
        "redis_us",
    ):
        if type(r[k]) not in (int, float) or not isfinite(r[k]) or r[k] < 0:
            return False
    return (
        r["drift_ns"] < 5_000_000
        and r["ack_ms"] <= r["control_ms"]
        and 295 <= r["control_ms"] <= 350
        and r["server_ms"] >= r["control_ms"]
        and r["client_ms"] >= r["control_ms"]
        and r["skew_ms"] < 5
    )


def answers(r):
    if r["client_ms"] - r["control_ms"] < 150:
        return {m: "H" for m in METHODS}
    d = {
        m: "B" if t >= 100 else "A"
        for m, t in zip(
            METHODS[:3],
            (r["redis_us"] / 1000, r["round_ms"], r["ping_ms"]),
            strict=True,
        )
    }
    d["agreement"] = d["ping"] if d["ping"] == d["round_trip"] else "?"
    return d


def evaluate(rows, control, formal):
    arms = host.FORMAL if formal else host.PILOT
    need(len(rows) == len(control) == len(arms))
    issues = []
    counts = {m: {a: Counter() for a in "HAB"} for m in METHODS}
    windows = []
    n = 4 if formal else 1
    for i, (arm, r, c) in enumerate(zip(arms, rows, control, strict=True), 1):
        need(r["arm"] == arm and r["seq"] == i)
        if (i - 1) % n == 0:
            windows.append(
                {"arm": arm, "short_but_late": 0, "hits": {m: 0 for m in METHODS}}
            )
        w = windows[-1]
        if checked(r, c):
            picks = answers(r)
            w["short_but_late"] += r["redis_us"] < 100000 and r["round_ms"] >= 150
        else:
            issues.append(i)
            picks = {m: "?" for m in METHODS}
        for m, x in picks.items():
            w["hits"][m] += x == arm
            counts[m][arm][x] += 1
    methods = [
        m
        for m in METHODS[1:]
        if all(w["hits"][m] >= (n if w["arm"] == "H" else min(3, n)) for w in windows)
        and not counts[m]["A"]["B"]
        and not counts[m]["B"]["A"]
    ]
    passed = (
        formal
        and not issues
        and bool(methods)
        and all(w["short_but_late"] >= 3 for w in windows if w["arm"] == "B")
    )
    return {
        "quality": not issues,
        "issues": issues,
        "windows": windows,
        "counts": counts,
        "rules": methods,
        "advance": passed,
    }


def collect(folder, formal=False):
    def stream(stem):
        return [json.loads(v) for v in (folder / stem).read_bytes().splitlines()]

    need(sum(p.stat().st_size for p in folder.iterdir()) < 32 * 1024**2)
    samples = stream("client.jsonl")
    control = stream("controller.jsonl")
    server = (folder / "server.jsonl").read_text(encoding="utf8")
    redis = (folder / "redis.json").read_bytes()
    warmups = validate_links(samples, redis)
    rows = [{k: v[k] for k in MEASUREMENTS} for v in join.join(samples, server, redis)]
    return {
        "warmups": warmups,
        "rows": rows,
        "control": control,
        **evaluate(rows, control, formal),
    }


def validate_links(samples, redis):
    log = json.loads(redis.decode("latin1"))
    pings = [
        (v[3][1], v[4])
        for v in reversed(log)
        if v[3][0].upper() == "PING"
        and len(v[3]) == 2
        and v[3][1].startswith("p")
        and len(v[3][1]) == 33
    ]
    expected = ["p" + v["trace"] for v in samples]
    reads = [(v[3][1], v[4]) for v in reversed(log) if v[3][0].upper() == "HMGET"]
    keys = ["d" + v["trace"] for v in samples]
    need(len(set(keys)) == len(keys) and 1 <= len(reads) - len(keys) <= 5)
    need(
        [x for x, _ in pings] == expected
        and [x for x, _ in reads[-len(keys) :]] == keys
    )
    links = {y for _, y in reads[-len(keys) :]}
    probes = {y for _, y in pings}
    need(len(links) == len(probes) == 1 and links.isdisjoint(probes))
    return len(reads) - len(keys)


def archive(folder):
    return {
        "smoke": collect(folder / "smoke"),
        "formal": collect(folder / "formal", True),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    for stage in ("smoke", "formal"):
        part = obj[stage]
        need(1 <= part["warmups"] <= 5)
        result = evaluate(part["rows"], part["control"], stage == "formal")
        need(all(part[k] == v for k, v in result.items()))
    return obj


if __name__ == "__main__":
    runs = verified()
    for trial, rec in runs.items():
        print(trial, rec["quality"], rec["advance"], h.encode(rec["counts"]))
