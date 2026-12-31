"""R424. Replay the single-channel GetCart experiment from its public rows."""

from collections import Counter
from math import isfinite
from pathlib import Path
from statistics import median

from scripts import harness_session as h

DOC = Path(__file__).resolve().parents[1] / "docs" / "CART_DEADLINE.json"
DIGEST = "c369e2034323f00e2498269c78899402afede66643bf80b9f79277e00d26859f"
ARMS = "HAHBBHA"
LIMITS = (120, 800, 800, 120) * 4
TIMEOUT = "DEADLINE_EXCEEDED"
TIMES = ("client_ms", "server_ms", "logged_ms", "outer_ms", "inner_ms")
FIELDS = {
    "seq",
    "window",
    "arm",
    "limit_ms",
    "code",
    "empty",
    "http",
    "redis_us",
    "clean",
    *TIMES,
}


def _validate(rows):
    if type(rows) is not list or len(rows) != len(ARMS) * len(LIMITS):
        raise ValueError("expected seven windows of sixteen requests")
    for i, r in enumerate(rows):
        w, j = divmod(i, len(LIMITS))
        if not (
            type(r) is dict
            and r.keys() == FIELDS
            and (r["seq"], r["window"], r["arm"], r["limit_ms"])
            == (i + 1, w + 1, ARMS[w], LIMITS[j])
            and all(type(r[k]) is int for k in ("seq", "window", "limit_ms"))
            and type(r["code"]) is str
            and r["code"].strip()
            and type(r["empty"]) is bool
            and type(r["clean"]) is bool
            and r["client_ms"] is not None
            and all(
                r[k] is None or (type(r[k]) is float and isfinite(r[k]) and r[k] >= 0)
                for k in TIMES
            )
            and all(
                r[k] is None or (type(r[k]) is int and r[k] >= 0)
                for k in ("http", "redis_us")
            )
        ):
            raise ValueError(f"invalid GetCart row {i + 1}")


def _logged(r):
    return all(r[k] is not None for k in ("server_ms", "http", "logged_ms"))


def _timely(r):
    return _logged(r) and r["logged_ms"] <= 500


def _decision(r):
    # Proxies, Redis, client times and the treatment label are audit evidence only.
    if r["code"] != TIMEOUT or not _timely(r):
        return "unknown"
    return "inner" if r["server_ms"] >= 100 else "outer"


def _hold(r):
    for side, arm in (("outer_ms", "A"), ("inner_ms", "B")):
        v = r[side]
        if v is None or not (235 <= v <= 320 if r["arm"] == arm else v < 60):
            return False
    return True


def _span(values):
    values = [v for v in values if v is not None]
    return [min(values), max(values)] if values else None


def _measure(rows):
    visible = [r for r in rows if _timely(r)]
    out = {
        "n": len(rows),
        "code": dict(Counter(r["code"] for r in rows)),
        "ok_empty": sum(r["code"] == "OK" and r["empty"] for r in rows),
        "timeouts": sum(r["code"] == TIMEOUT for r in rows),
        "http": dict(Counter(str(r["http"]) for r in visible)),
        "http_all": dict(
            Counter(str(r["http"]) for r in rows if r["http"] is not None)
        ),
        "missing_log": sum(not _logged(r) for r in rows),
        "late_log": sum(_logged(r) and not _timely(r) for r in rows),
        "visible": len(visible),
        "server_ge_100": sum(
            r["server_ms"] >= 100 for r in rows if r["server_ms"] is not None
        ),
        "ranges": {k: _span(r[k] for r in rows) for k in (*TIMES, "redis_us")},
    }
    if rows[0]["limit_ms"] == 120:
        votes = Counter(_decision(r) for r in rows)
        out["decision"] = {k: votes[k] for k in ("outer", "inner", "unknown")}
    return out


def _summarize(rows):
    out = {
        str(ms): _measure([r for r in rows if r["limit_ms"] == ms]) for ms in (120, 800)
    }
    # Within adjacent pairs only. This retrospective difference never votes.
    changes = []
    for i in range(0, len(rows), 2):
        short, long = sorted(rows[i : i + 2], key=lambda r: r["limit_ms"])
        if _logged(short) and _logged(long):
            changes.append(short["server_ms"] - long["server_ms"])
    out["short_minus_long_server_ms"] = {
        "n": len(changes),
        "range": _span(changes),
        "median": median(changes) if changes else None,
    }
    return out


def replay(rows):
    """Only the 120 ms intervention arms vote. Check each eight-vote window separately."""
    _validate(rows)
    windows = []
    for i, arm in enumerate(ARMS):
        cells = _summarize(rows[16 * i : 16 * (i + 1)])
        vote = cells["120"]["decision"]
        passed = None
        if arm != "H":
            right, wrong = ("outer", "inner") if arm == "A" else ("inner", "outer")
            passed = vote[right] >= 7 and vote[wrong] == 0
        windows.append({"window": i + 1, "arm": arm, **cells, "direction_ok": passed})
    conditions = {a: _summarize([r for r in rows if r["arm"] == a]) for a in "HAB"}
    a, b = (conditions[x]["120"] for x in "AB")
    disjoint = bool(a["http"] and b["http"]) and a["http"].keys().isdisjoint(b["http"])
    separates = disjoint and all(x["visible"] == x["n"] for x in (a, b))

    def failed(check):
        return [r["seq"] for r in rows if not check(r)]

    problems = {
        "unclean": failed(lambda r: r["clean"]),
        "missing_log": failed(_logged),
        "missing_redis": failed(lambda r: r["redis_us"] is not None),
        "hold": failed(_hold),
        "healthy": failed(
            lambda r: (
                r["arm"] != "H"
                or (
                    r["code"] == "OK"
                    and r["empty"]
                    and r["http"] == 200
                    and r["server_ms"] is not None
                    and r["server_ms"] < 100
                )
            )
        ),
        "timeout": failed(
            lambda r: (
                r["arm"] == "H"
                or r["limit_ms"] != 120
                or (r["code"] == TIMEOUT and not r["empty"])
            )
        ),
        "recovery": failed(
            lambda r: r["limit_ms"] != 800 or (r["code"] == "OK" and r["empty"])
        ),
    }
    gate = {key: not ids for key, ids in problems.items()}
    gate["direction"] = all(w["direction_ok"] is not False for w in windows)
    passed = all(gate.values())
    return {
        "n": len(rows),
        "windows": windows,
        "conditions": conditions,
        "problems": problems,
        "gate": gate,
        "passed": passed,
        "visible_http_disjoint": disjoint,
        "http_separates": separates,
        "advance": passed and not separates,
    }


def verified():
    data = h.get(DOC)
    if (
        h.digest(data) != DIGEST
        or type(data) is not dict
        or data.keys() != {"rows", "result"}
        or h.encode(data["result"]) != h.encode(replay(data["rows"]))
    ):
        raise ValueError("R424 archive or replay mismatch")
    return data


if __name__ == "__main__":
    result = verified()["result"]
    print(
        result["conditions"],
        result["gate"],
        result["http_separates"],
        result["advance"],
    )
