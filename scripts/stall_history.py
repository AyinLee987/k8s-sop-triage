"""R441. Compare retained periodic Redis probes with a fresh check at GetCart return."""

import json
from collections import Counter
from random import Random

from scripts import cart_stall_result as prior

h, need = prior.h, prior.need
DOC = prior.DOC.with_name("STALL_HISTORY.json")
DIGEST = "95995d320ac9649ac9ca6455a3e10968cc5eeb55b8133b8ddfed8cf8efbf379d"
MS = 1_000_000
INTERVALS = (100, 1000)
BUDGETS = (0, 50, 500)
METHODS = ("100", "1000", "after", "wire", "sync")


def classify(observations, end, grace):
    """Do not read the future reply time when only the flight is known."""
    cutoff = end + grace * MS
    starts = [(a, b) for a, b in observations if a <= cutoff]
    done = [(a, b) for a, b in starts if b <= cutoff]
    positive = [b for a, b in done if b - a >= 100 * MS]
    lower = any(cutoff - a >= 100 * MS for a, b in starts if b > cutoff)
    pending = len(starts) - len(done)
    if positive:
        label = "slow"
    elif lower:
        label = "bound"
    elif pending:
        label = "pending"
    elif done:
        label = "fast"
    else:
        label = "absent"
    return {
        "label": label,
        "sent": len(starts),
        "pending": pending,
        "lower": lower,
        "seen_ns": min(positive) - end if positive else None,
    }


def probes(period, origin):
    out = {k: period[k] for k in ("phases",)}
    out["stop"] = period["stop"] - origin
    for f in INTERVALS:
        out[str(f)] = [
            [None if n is None else n - origin for n in triple]
            for triple in period[str(f)]
        ]
    return out


def export(samples, formal):
    steps = 4 if formal else 1
    windows = []
    calls = []
    for i, v in enumerate(samples):
        row = v["history"]
        need(
            row["window"] == 1 + i // steps
            and ("periodic" in row) == ((i + 1) % steps == 0)
        )
        if "periodic" in row:
            period = row["periodic"]
            origin = period["origin"]
            windows.append(probes(period, origin))
            for x in samples[i + 1 - steps : i + 1]:
                data = x["history"]
                calls.append(
                    {
                        **{k: data[k] - origin for k in ("sent", "call", "end")},
                        "after": [t - origin for t in data["after"]],
                    }
                )
    return {"periods": windows, "calls": calls}


def samples_for(call, window, r):
    sent, end = call["sent"], call["end"]
    result = {"after": [call["after"]]}
    for key in ("100", "1000"):
        result[key] = [
            (a, b) for _, a, b in window[key] if a is not None and sent <= a < end
        ]
    result["wire"] = [(sent, sent + round(r["round_ms"] * MS))]
    ping = sent + round(r["skew_ms"] * MS)
    result["sync"] = [(ping, ping + round(r["ping_ms"] * MS))]
    return result


def validate(data, formal):
    ref = data["control_group"]
    quality = prior.evaluate(ref["rows"], ref["control"], formal)
    need(all(ref[k] == v for k, v in quality.items()))
    n = 4 if formal else 1
    periods = data["periods"]
    calls = data["calls"]
    need(len(calls) == n * len(periods) == len(ref["rows"]))
    costs = {str(f): Counter() for f in INTERVALS}
    costs["after"] = {"actual": len(calls)}
    rng = Random(202701441)
    for j, w in enumerate(periods):
        phases = [rng.randrange(f * MS) for f in INTERVALS]
        need(w["phases"] == phases)
        for f, p in zip(INTERVALS, phases, strict=True):
            seq = w[str(f)]
            need([t[0] for t in seq] == list(range(p, w["stop"], f * MS)))
            prev = -1
            for tick, a, b in seq:
                counter = costs[str(f)]
                counter["planned"] += 1
                if a is None:
                    need(b is None)
                    counter["skipped"] += 1
                    continue
                need(tick <= a < w["stop"] and prev <= a < b)
                prev = b
                counter["actual"] += 1
        last = -1
        for i in range(j * n, (j + 1) * n):
            t = calls[i]
            r = ref["rows"][i]
            a, b = t["after"]
            need(last < t["call"] <= t["sent"] < t["end"] <= a < b)
            need(t["end"] <= w["stop"])
            need(abs(t["end"] - t["call"] - r["client_ms"] * MS) <= 1)
            last = b
    return costs


def evaluate(data, formal):
    costs = validate(data, formal)
    ref = data["control_group"]
    n = 4 if formal else 1
    totals = {
        str(g): {k: {a: Counter() for a in "HAB"} for k in METHODS} for g in BUDGETS
    }
    windows = []
    for i, (r, t) in enumerate(zip(ref["rows"], data["calls"], strict=True)):
        arm = r["arm"]
        if i % n == 0:
            windows.append({"arm": arm, "hits": dict.fromkeys(METHODS, 0)})
        series = samples_for(t, data["periods"][i // n], r)
        for m in METHODS:
            for ms in BUDGETS:
                d = classify(series[m], t["end"], ms)
                bucket = totals[str(ms)][m][arm]
                bucket[d["label"]] += 1
                bucket["inflight"] += d["pending"] > 0
                bucket["long_flight"] += d["lower"]
                if ms == 500 and d["label"] == "slow":
                    windows[-1]["hits"][m] += 1
    primary = totals["500"]
    keep = (
        formal
        and ref["quality"]
        and ref["advance"]
        and all(
            w["hits"]["100"] >= 3 if w["arm"] == "B" else not w["hits"]["100"]
            for w in windows
        )
        and all(
            primary["100"]["B"]["slow"] > primary[k]["B"]["slow"]
            for k in ("1000", "after")
        )
    )
    return {
        "quality": ref["quality"],
        "issues": ref["issues"],
        "costs": costs,
        "totals": totals,
        "windows": windows,
        "keep": keep,
    }


def check_logs(folder, costs):
    log = json.loads((folder / "redis.json").read_bytes().decode("latin1"))
    commands = [(v[3], v[4]) for v in reversed(log)]
    links = {
        cid
        for cmd, cid in commands
        if cmd[0].upper() == "HMGET"
        or (cmd[0].upper() == "PING" and len(cmd) == 2 and cmd[1].startswith("p"))
    }
    need(len(links) == 2)
    for letter, name in zip("uvw", ("100", "1000", "after"), strict=True):
        hits = [
            (cmd[1], cid)
            for cmd, cid in commands
            if cmd[0].upper() == "PING" and len(cmd) == 2 and cmd[1].startswith(letter)
        ]
        need(
            [tag for tag, _ in hits]
            == [f"{letter}{i + 1}" for i in range(costs[name]["actual"])]
        )
        sockets = {cid for _, cid in hits}
        need(len(sockets) == 1 and links.isdisjoint(sockets))
        links.update(sockets)


def collect(folder, formal=False):
    base = prior.collect(folder, formal)
    samples = [
        json.loads(v) for v in (folder / "client.jsonl").read_bytes().splitlines()
    ]
    data = {"control_group": base, **export(samples, formal)}
    score = evaluate(data, formal)
    check_logs(folder, score["costs"])
    return {**data, **score}


def archive(folder):
    return {
        "smoke": collect(folder / "smoke"),
        "formal": collect(folder / "formal", True),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    for stage in ("smoke", "formal"):
        r = obj[stage]
        result = evaluate(r, stage == "formal")
        need(all(r[k] == v for k, v in result.items()))
    return obj


if __name__ == "__main__":
    d = verified()["formal"]
    print(d["costs"], d["keep"], h.encode(d["totals"]["500"]))
