"""R447. Detect a second process stall and measure the separate change in total latency."""

import json
import re
from collections import Counter
from statistics import median

from experiments.business import stall_dual as host
from scripts import cart_stall_result as prev

h, need = prev.h, prev.need
DOC = prev.DOC.with_name("STALL_CONCURRENT.json")
DIGEST = "cddecfaa5eaaba4bef40df506ba176d76e16a6ad5299919165cea9202428c9ac"
MS = 1_000_000
HEALTH = "/grpc.health.v1.Health/Check"


def strip_health(samples, server):
    """Verify health identities independently, then reuse the unmodified GetCart parser."""
    health = []
    other = []
    for line in server.splitlines():
        _, _, body = line.partition(" ")
        if body.startswith("{"):
            e = json.loads(body)
            if (
                e.get("Category") == "Microsoft.AspNetCore.Hosting.Diagnostics"
                and e["State"].get("Path") == HEALTH
            ):
                state = e["State"]
                need(state["Method"] == "POST" and state["Protocol"] == "HTTP/2")
                if e["EventId"] == 2:
                    need(state["StatusCode"] == 200)
                vals = []
                for k in ("TraceId", "RequestId", "ConnectionId"):
                    (v,) = [s[k] for s in e["Scopes"] if k in s]
                    vals.append(v)
                health.append((e["EventId"], *vals))
                continue
        other.append(line)
    n = len(samples)
    # One warm-up on the dedicated channel.
    need(len(health) == 2 * (n + 1))
    headers = health[::2]
    for p, q in zip(headers, health[1::2], strict=True):
        need(
            p[0] == 1
            and q[0] == 2
            and p[1:] == q[1:]
            and re.fullmatch("[a-f0-9]{32}", p[1])
        )
    need(
        len({v[3] for v in headers}) == 1
        and len({v[2] for v in headers}) == len(headers)
    )
    need([v[1] for v in headers[1:]] == [s["health"]["trace"] for s in samples])
    need(len({v[1] for v in headers} | {s["trace"] for s in samples}) == 2 * n + 1)
    return "\n".join(other)


def validate_control(r, c):
    if (c["seq"], c["arm"]) != (r["seq"], r["arm"]):
        return False
    plan = host.PLAN[r["arm"]]
    if plan.keys() != c["verified"].keys() or plan.keys() != c["release"].keys():
        return False
    if not 0 <= c["ready"] <= c["sent"] <= c["end"]:
        return False
    last = c["sent"]
    for key, delay in sorted(plan.items(), key=lambda v: v[1]):
        if not 0 <= c["verified"][key] <= c["ready"]:
            return False
        a, b = c["release"][key]
        if not (last <= a <= b <= c["end"] and a - c["sent"] >= delay * MS):
            return False
        last = b
    return True


def checked(r, c):
    if not validate_control(r, c):
        return False
    if not (
        r["check_code"] == "OK"
        and type(r["serving"]) is bool
        and type(r["lag_ns"]) is int
        and 0 <= r["lag_ns"] < 5 * MS
        and type(r["health_ns"]) is int
        and r["health_ns"] >= 0
    ):
        return False
    # Reuse the R439 measurement requirements only. The controller now has
    # one release record per participant, verified separately above.
    return prev.measurements_ok(r)


def classify(r):
    residual = r["client_ms"] - r["control_ms"] - r["round_ms"]
    return {
        "status": not r["serving"],
        "health": r["health_ns"] >= 100 * MS,
        "residual": residual >= 100,
    }


def comparison(rows):
    out = []
    for i in range(0, 84, 21):
        block = rows[i : i + 21]
        latencies = {
            arm: median(
                r["client_ms"] - r["control_ms"] for r in block if r["arm"] == arm
            )
            for arm in host.PLAN
        }
        out.append(
            {
                "medians": latencies,
                "delta": {
                    a + b: latencies[a] - latencies[b]
                    for a, b in ("Db", "Ea", "EB", "DA")
                },
            }
        )
    return out


def evaluate(rows, control, formal=False):
    pattern = host.FORMAL if formal else host.PILOT
    need(len(rows) == len(control) == len(pattern))
    windows = []
    counts = {a: Counter() for a in host.PLAN}
    issues = []
    for i, (a, r, c) in enumerate(zip(pattern, rows, control, strict=True), 1):
        need(r["seq"] == i and r["arm"] == a)
        if not formal or (i - 1) % 3 == 0:
            windows.append({"arm": a, "health": 0})
        if not checked(r, c):
            issues.append(i)
            continue
        flags = classify(r)
        counts[a].update(flags)
        counts[a]["checked"] += 1
        counts[a]["slow"] += r["client_ms"] - r["control_ms"] >= 150
        windows[-1]["health"] += flags["health"]
    independent = not issues and not any(counts[k]["health"] for k in ("B", "b"))
    effects = comparison(rows) if formal and not issues else []
    passed = (
        formal
        and independent
        and all(
            w["health"] >= 2 if "A" in host.PLAN[w["arm"]] else w["health"] == 0
            for w in windows
        )
        and counts["D"]["residual"] <= 2
        and sum(abs(b["delta"]["Db"]) <= 50 for b in effects) >= 3
        and sum(b["delta"]["EB"] >= 150 for b in effects) >= 3
    )
    return {
        "quality": not issues,
        "issues": issues,
        "independent": independent,
        "counts": counts,
        "windows": windows,
        "effects": effects,
        "passed": passed,
    }


def collect(folder, formal=False):
    def stream(stem):
        return [json.loads(v) for v in (folder / stem).read_bytes().splitlines()]

    need(sum(p.stat().st_size for p in folder.iterdir()) < 32 * 1024**2)
    samples = stream("client.jsonl")
    controls = stream("controller.jsonl")
    redis = (folder / "redis.json").read_bytes()
    warmups = prev.validate_links(samples, redis)
    server = strip_health(samples, (folder / "server.jsonl").read_text(encoding="utf8"))
    rows = []
    for r, s in zip(prev.join.join(samples, server, redis), samples, strict=True):
        m = s["health"]
        rows.append(
            {
                **{k: r[k] for k in prev.MEASUREMENTS},
                "lag_ns": m["sent_ns"],
                "health_ns": m["elapsed_ns"],
                "check_code": m["code"],
                "serving": m["serving"],
            }
        )
    return {
        "rows": rows,
        "control": controls,
        "warmups": warmups,
        **evaluate(rows, controls, formal),
    }


def archive(folder):
    need(
        sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()) <= 32 * 1024**2
    )
    return {v: collect(folder / v, v == "formal") for v in ("smoke", "formal")}


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST)
    for v in ("smoke", "formal"):
        d = doc[v]
        need(1 <= d["warmups"] <= 5)
        scores = evaluate(d["rows"], d["control"], v == "formal")
        need(all(d[k] == value for k, value in scores.items()))
    return doc


if __name__ == "__main__":
    d = verified()["formal"]
    print(h.encode(d["counts"]), d["passed"], h.encode(d["effects"]))
