"""Serial cart replay: split a fixed set of requests before recomputing p95."""

from __future__ import annotations

from scripts import cart_limit_replay as cart

require = cart.require
MS = 1_000_000
TARGET = cart.THRESHOLD


def p95(rows, key):
    ordered = sorted(rows, key=lambda x: (key(x), x["seq"]))
    point = ordered[(95 * len(ordered) - 1) // 100]
    return key(point), point["seq"]


def rerank(rows):
    require(rows and len({r["seq"] for r in rows}) == len(rows))
    for r in rows:
        require(all(cart.integer(r[k]) for k in cart.TIMES))
        require(r["post_ns"] + r["get_ns"] == r["elapsed_ns"])
    full, original = p95(rows, lambda r: r["elapsed_ns"])
    post, post_rank = p95(rows, lambda r: r["post_ns"])
    get, new = p95(rows, lambda r: r["elapsed_ns"] - r["post_ns"])
    # Half-nanosecond ticks avoid rounding the modified latency.
    half_ticks, mid = p95(rows, lambda r: 2 * r["get_ns"] + r["post_ns"])
    (at_rank,) = [r["post_ns"] for r in rows if r["seq"] == original]
    require(get == cart.summary(r["get_ns"] for r in rows)[1])
    require(2 * get <= half_ticks <= 2 * full)
    return {
        "full_ns": full,
        "post_ns": post,
        "get_ns": get,
        "at_rank_ns": at_rank,
        "upper_ns": full - get,
        "half_saving_ticks": 2 * full - half_ticks,
        "positions": [original, post_rank, mid, new],
    }


def window(data):
    rows = data["rows"]
    result = rerank(rows)
    for key in cart.TIMES:
        field = key if key != "elapsed_ns" else "full_ns"
        require(result[field] == cart.summary(r[key] for r in rows)[1])
    dropped = [rerank(rows[:i] + rows[i + 1 :])["upper_ns"] for i in range(len(rows))]
    return {
        "stage": data["stage"],
        "arm": data["arm"],
        **result,
        "loo_ns": [min(dropped), max(dropped)],
        "flips": sum((x >= TARGET) != (result["upper_ns"] >= TARGET) for x in dropped),
    }


def replay():
    data = cart.h.get(cart.FILE)
    checks = cart.replay(data)
    require(
        len(data) == 8
        and all(x["valid"] and x["client"]["complete"] == 32 for x in checks["windows"])
    )
    return [window(row) for row in data]


def summarize(data):
    def compare(k):
        return {
            "high": [r["stage"] for r in data if r[k] >= TARGET > r["upper_ns"]],
            "low": [r["stage"] for r in data if r[k] < TARGET <= r["upper_ns"]],
        }

    return {
        "post": compare("post_ns"),
        "at_rank": compare("at_rank_ns"),
        "possible": [r["stage"] for r in data if r["upper_ns"] >= TARGET],
        "half": [r["stage"] for r in data if r["half_saving_ticks"] >= 2 * TARGET],
        "reordered": [
            r["stage"] for r in data if r["positions"][0] != r["positions"][-1]
        ],
        "flipped": [r["stage"] for r in data if r["flips"]],
    }


if __name__ == "__main__":
    result = replay()
    print(cart.h.encode({"windows": result, "summary": summarize(result)}))
