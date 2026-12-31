"""R445. Compare a new connection via the same relay with a bypass to the same instance."""

import json
from collections import Counter
from math import isfinite

from scripts import cart_stall_result as prev

host, h, need = prev.host, prev.h, prev.need
DOC = prev.DOC.with_name("STALL_ROUTES.json")
DIGEST = "004c003411b09a06238772606745e71af0a3eb4586932c8de2ef9c47b9dfb2cf"
METHODS = ("wire", "ping", "bypass", "same", "pair", "triple")
ARMS = "HABC"


def predict(client, wire, ping, bypass):
    # No pause identities, process addresses, sequence numbers or command order.
    if client < 150:
        return {m: "H" for m in METHODS}
    w, p, d = (x >= 100 for x in (wire, ping, bypass))
    answer = {m: "B" if v else "A" for m, v in zip(METHODS[:3], (w, p, d), strict=True)}
    answer["same"] = answer["wire"] if w == p else "?"
    answer["pair"] = {
        (False, False): "A",
        (True, True): "B",
        (True, False): "C",
        (False, True): "?",
    }[w, d]
    answer["triple"] = answer["pair"] if w == p else "?"
    return answer


def verify_links(samples, log, ips):
    """Check the actual peer and request tag in *one* Redis SLOWLOG before discarding addresses."""
    need(set(ips) == {"relay", "bridge", "redis"} and len(set(ips.values())) == 3)
    tags = [s["trace"] for s in samples]
    need(tags and len(tags) == len(set(tags)))
    streams = {"p": [], "q": [], "d": []}
    warmed = set()
    for v in reversed(log):
        cmd = v[3]
        peer = v[4]
        if cmd[0].upper() == "HMGET":
            streams["d"].append((cmd[1], peer))
        if cmd[0].upper() == "PING":
            if len(cmd) == 1 and not any(streams[k] for k in "pq"):
                warmed.add(peer)
            elif len(cmd) == 2 and len(cmd[1]) == 33 and cmd[1][0] in "pq":
                streams[cmd[1][0]].append((cmd[1], peer))
    warmups = len(streams["d"]) - len(tags)
    need(1 <= warmups <= 5)
    streams["d"] = streams["d"][warmups:]
    links = set()
    for key, pairs in streams.items():
        need([name for name, _ in pairs] == [key + s for s in tags])
        peers = {peer for _, peer in pairs}
        need(len(peers) == 1 and not links & peers)
        peer = next(iter(peers))
        need(peer.rsplit(":", 1)[0] == ips["bridge" if key == "q" else "relay"])
        if key != "d":
            need(peer in warmed)
        links.update(peers)
    return warmups


def checked(r, c):
    return (
        prev.checked(r, c)
        and all(
            type(r[k]) in (int, float) and isfinite(r[k]) and r[k] >= 0
            for k in ("bypass_ms", "bypass_skew_ms")
        )
        and r["skew_ms"] <= r["bypass_skew_ms"] < 5
    )


def evaluate(rows, control, formal):
    schedule = host.ROUTE_FORMAL if formal else host.ROUTE_PILOT
    need(len(rows) == len(control) == len(schedule))
    counts = {m: {arm: Counter() for arm in ARMS} for m in METHODS}
    windows = []
    issues = []
    for i, (r, c, arm) in enumerate(zip(rows, control, schedule, strict=True), 1):
        need(r["seq"] == i and r["arm"] == arm)
        if not formal or (i - 1) % 4 == 0:
            windows.append({"arm": arm, "correct": {m: 0 for m in METHODS}})
        if checked(r, c):
            answers = predict(
                r["client_ms"] - r["control_ms"],
                r["round_ms"],
                r["ping_ms"],
                r["bypass_ms"],
            )
        else:
            issues.append(i)
            answers = {m: "?" for m in METHODS}
        for m, v in answers.items():
            counts[m][arm][v] += 1
            windows[-1]["correct"][m] += v == arm
    passed = []
    if formal and not issues and counts["same"]["C"]["B"] >= 12:
        for m in ("pair", "triple"):
            if all(
                w["correct"][m] >= (4 if w["arm"] == "H" else 3) for w in windows
            ) and all(
                not n
                for arm, ct in counts[m].items()
                for pred, n in ct.items()
                if pred not in (arm, "?")
            ):
                passed.append(m)
    return {
        "quality": not issues,
        "issues": issues,
        "counts": counts,
        "windows": windows,
        "passed": passed,
    }


def collect(folder, formal=False):
    need(sum(p.stat().st_size for p in folder.iterdir()) < 32 * 1024**2)

    def stream(stem):
        return [json.loads(v) for v in (folder / stem).read_bytes().splitlines()]

    samples = stream("client.jsonl")
    controls = stream("controller.jsonl")
    payload = (folder / "redis.json").read_bytes()
    count = verify_links(
        samples, json.loads(payload.decode("latin1")), h.get(folder / "sources.json")
    )
    server = (folder / "server.jsonl").read_text(encoding="utf8")
    keys = (*prev.MEASUREMENTS, "bypass_ms", "bypass_skew_ms")
    rows = [{k: r[k] for k in keys} for r in prev.join.join(samples, server, payload)]
    return {
        "rows": rows,
        "control": controls,
        "warmups": count,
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
    print(h.encode(d["counts"]), d["passed"])
