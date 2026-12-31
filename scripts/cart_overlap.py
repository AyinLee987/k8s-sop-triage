"""R428. How much client time could have overlapped this one server request?"""

import json
from collections import Counter
from fractions import Fraction

from scripts import cart_deadline_join as join
from scripts import cart_frame_result as source

need, h = source.require, source.h
DOC = source.DOC.with_name("CART_OVERLAP.json")
DIGEST = "8fe06204b8322ac72490586192f53455215f35fda5e1cddb4cfa003fd96a8ad9"
EPS = (0, 1, 5, 25, 100)
MODES = ("duration", "finish", "start", "both")
MS = 1_000_000
TOL = 100_000


def limits(c, s, latest_finish=None, latest_start=None, tol=TOL):
    """All arguments are integer nanoseconds. Time 0 is the client start.

    The server starts at x>=0. All clock assumptions are one-sided upper
    limits. A late log does not imply a late service event.
    """
    need(all(type(v) is int for v in (c, s, tol)) and 0 <= tol < min(c, s))
    need(all(v is None or type(v) is int for v in (latest_finish, latest_start)))
    cl, ch = c - tol, c + tol
    sl, sh = s - tol, s + tol
    if latest_finish is not None:
        sh = min(sh, latest_finish)
    if sl > sh or (latest_start is not None and latest_start < 0):
        return {"decision": "conflict"}
    # Smallest S yields the latest feasible start and the least overlap.
    # If unbounded, starting at ch already suffices to minimize overlap.
    u = ch
    if latest_start is not None:
        u = min(u, latest_start)
    if latest_finish is not None:
        u = min(u, latest_finish - sl)

    def overlap(client):
        return max(0, min(sl, client - u))

    # min(sl/C,1-U/C) can have an interior maximum, but not an interior minimum.
    low = min(Fraction(overlap(a), a) for a in (cl, ch))
    high = min(Fraction(1), Fraction(sh, cl))
    need(0 <= low <= high <= 1)
    direction = (
        "inner"
        if low > Fraction(1, 2)
        else "outer"
        if high < Fraction(1, 2)
        else "unknown"
    )
    return {
        "decision": direction,
        "ns": [overlap(cl), min(sh, ch)],
        "ppm": [int(low * MS), -(-high.numerator * MS // high.denominator)],
    }


def records(folder):
    data = source.verified()
    need(source.archive(folder) == data)
    clients = [
        json.loads(line) for line in (folder / "client.jsonl").read_bytes().splitlines()
    ]
    _, events = join.events((folder / "server.jsonl").read_text(encoding="utf8"))
    out = []
    for q, r in zip(clients, data["rows"], strict=True):
        if r["code"] != source.previous.TIMEOUT:
            continue
        first, second = events[q["trace"]]
        need(first[0] == 1 and second[0] == 2 and first[1] == second[1])
        start, end = first[2] - q["start"], second[2] - q["start"]
        need(0 <= start <= end <= 500 * MS and end == round(r["logged_ms"] * MS))
        out.append({"seq": r["seq"], "start_ns": start})
    return out


def interval(r, v, mode, eps):
    need(mode in MODES and eps in EPS)
    return limits(
        round(r["client_ms"] * MS),
        round(r["server_ms"] * MS),
        round(r["logged_ms"] * MS) + eps * MS if mode in ("finish", "both") else None,
        v["start_ns"] + eps * MS if mode in ("start", "both") else None,
    )


def replay(times):
    data = source.verified()
    evidence = [
        (r, f)
        for r, f in zip(data["rows"], data["frames"], strict=True)
        if r["code"] == source.previous.TIMEOUT
    ]
    need(len(times) == len(evidence) == 32)
    audit = []
    for v, (r, f) in zip(times, evidence, strict=True):
        need(set(v) == {"seq", "start_ns"} and r["seq"] == v["seq"])
        need(
            type(v["start_ns"]) is int
            and 0 <= v["start_ns"] <= r["logged_ms"] * MS <= 500 * MS
        )
        audit.append(
            {
                "window": r["window"],
                "seq": v["seq"],
                "finish_minus_duration_ns": round(
                    (r["logged_ms"] - r["server_ms"]) * MS
                ),
                "cache_after_start_ns": round(f["cache_received_ms"] * MS)
                - v["start_ns"],
                "drift_ns": f["drift_ns"],
            }
        )
    report = {}
    for mode in MODES:
        table = {}
        for eps in EPS:
            votes = [
                interval(r, v, mode, eps)
                for v, (r, _) in zip(times, evidence, strict=True)
            ]
            windows = {str(w): Counter() for w in [2, 4, 5, 7]}
            wrong = []
            for vote, (r, _) in zip(votes, evidence, strict=True):
                choice = vote["decision"]
                windows[str(r["window"])][choice] += 1
                if (
                    choice in ("inner", "outer")
                    and choice != {"A": "outer", "B": "inner"}[r["arm"]]
                ):
                    wrong.append(r["seq"])
            row = {
                "windows": {w: dict(c) for w, c in windows.items()},
                "opposite": wrong,
                "total": dict(Counter(v["decision"] for v in votes)),
            }
            table[str(eps)] = row
        report[mode] = table

    def accept(mode):
        for e in ("5", "25"):
            row = report[mode][e]
            if row["opposite"] or row["total"].get("conflict"):
                return False
            for win in ("4", "5"):
                if (
                    row["windows"][win].get("inner", 0)
                    - report["duration"][e]["windows"][win].get("inner", 0)
                    < 7
                ):
                    return False
        return True

    selected = next((k for k in ("finish", "start") if accept(k)), None)
    return {"audit": audit, "counts": report, "selected": selected}


def collect(folder):
    times = records(folder)
    return {"source": source.DIGEST, "times": times, "result": replay(times)}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["source"] == source.DIGEST)
    need(d["result"] == replay(d["times"]))
    return d


if __name__ == "__main__":
    out = verified()["result"]
    for name, group in out["counts"].items():
        print(name, {k: v["total"] for k, v in group.items()})
    print("selected", out["selected"])
