"""R425. Compare evidence at client return and at 500ms, without inferring delivery."""

from collections import Counter
from math import isfinite
from pathlib import Path

from scripts import cart_deadline_replay as previous
from scripts import harness_session as h
from scripts.cart_frame_audit import require

DOC = Path(__file__).resolve().parents[1] / "docs" / "CART_FRAMES.json"
DIGEST = "02ffee71d787b3a61667fa5aa5add47797147c341a3dd1e2f3b49657c0b87be4"
OPTIONAL = (
    "client_rst_ms",
    "server_rst_ms",
    "end_ms",
    "data_ms",
    "handed_ms",
    "held_ms",
)
CACHE = ("cache_received_ms", "cache_handed_ms", "cache_held_ms")


def check_frame(f):
    require(
        f.keys()
        == {*OPTIONAL, *CACHE, "client_rst", "server_rst", "headers", "drift_ns"}
    )
    for name in ("headers", "drift_ns"):
        require(type(f[name]) is int and f[name] >= 0)
    for name in OPTIONAL + CACHE:
        v = f[name]
        if name in OPTIONAL and v is None:
            continue
        require(type(v) is float and isfinite(v) and v >= 0)
    for name in ("client_rst", "server_rst"):
        require((f[name] is None) == (f[name + "_ms"] is None))
        if f[name] is not None:
            require(type(f[name]) is int and 0 <= f[name] < 2**32)
    for first, sent, hold in (CACHE, OPTIONAL[-3:]):
        require((f[first] is None) == (f[sent] is None) == (f[hold] is None))
        if f[first] is not None:
            require(f[sent] >= f[first] and abs(f[sent] - f[first] - f[hold]) < 0.0002)


def frame_ok(row, f):
    body = f["data_ms"] is not None
    finished = any(f[k] is not None for k in ("end_ms", "server_rst", "client_rst"))
    short_b = row["arm"] == "B" and row["limit_ms"] == 120
    if f["drift_ns"] >= 5_000_000 or not finished or not (body or short_b):
        return False
    if body and not f["headers"]:
        return False
    for value, arm in ((f["cache_held_ms"], "B"), (f["held_ms"], "A")):
        if value is None:
            continue
        if not (235 <= value <= 320 if row["arm"] == arm else value < 60):
            return False
    return True


def decision(row, cutoff):
    # Only the code, visibility time and server duration enter the prediction.
    if (
        row["code"] != previous.TIMEOUT
        or row["logged_ms"] is None
        or row["logged_ms"] > cutoff
        or row["server_ms"] is None
    ):
        return "unknown"
    return "inner" if row["server_ms"] >= 100 else "outer"


def summary(pairs):
    def count(fn):
        return sum(bool(fn(row, frame)) for row, frame in pairs)

    def choices(when):
        return dict(Counter(decision(r, when(r)) for r, _ in pairs))

    return {
        "n": len(pairs),
        "at_return": choices(lambda r: r["client_ms"]),
        "by_500": choices(lambda r: 500),
        "response_headers": count(lambda r, f: f["headers"]),
        "body": count(lambda r, f: f["data_ms"] is not None),
        "response_end": count(lambda r, f: f["end_ms"] is not None),
        "client_reset": dict(
            Counter(
                str(f["client_rst"]) for _, f in pairs if f["client_rst"] is not None
            )
        ),
        "server_reset": dict(
            Counter(
                str(f["server_rst"]) for _, f in pairs if f["server_rst"] is not None
            )
        ),
        "body_after_return": count(
            lambda r, f: f["handed_ms"] is not None and f["handed_ms"] > r["client_ms"]
        ),
        "client_reset_before_cache_handoff": count(
            lambda r, f: (
                f["client_rst_ms"] is not None
                and f["client_rst_ms"] < f["cache_handed_ms"]
            )
        ),
        "outer_bytes_without_body": count(
            lambda r, f: r["outer_ms"] is not None and f["data_ms"] is None
        ),
        "max_drift_ns": max(f["drift_ns"] for _, f in pairs),
    }


def replay(rows, frames):
    old = previous.replay(rows)
    pairs = list(zip(rows, frames, strict=True))
    for f in frames:
        check_frame(f)
    missing = [r["seq"] for r, f in pairs if not frame_ok(r, f)]
    groups = {}
    for arm in "HAB":
        groups[arm] = {}
        for ms in (120, 800):
            groups[arm][str(ms)] = summary(
                [(r, f) for r, f in pairs if r["arm"] == arm and r["limit_ms"] == ms]
            )
    # Preserve the previous audit. In this new trial validate actual application
    # messages instead of requiring any arbitrary bytes on both connections.
    ok = not missing and all(v for k, v in old["gate"].items() if k != "hold")
    return {
        "groups": groups,
        "frame_issues": missing,
        "old_gate": old["gate"],
        "old_problems": old["problems"],
        "old_passed": old["passed"],
        "http_separates": old["http_separates"],
        "advance": ok and not old["http_separates"],
    }


def archive(folder):
    from scripts.cart_frame_audit import collect

    rows, frames = collect(folder)
    return {"rows": rows, "frames": frames, "result": replay(rows, frames)}


def verified():
    d = h.get(DOC)
    require(h.digest(d) == DIGEST and set(d) == {"rows", "frames", "result"})
    require(h.encode(d["result"]) == h.encode(replay(d["rows"], d["frames"])))
    return d


if __name__ == "__main__":
    print(verified()["result"])
