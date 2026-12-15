"""Swap two synthetic durations while preserving the full original monitor summary.

Replay the real pilot prompt builder and optionally a pinned local tokenizer.
No scenario files, model calls, Kubernetes commands or archived traces.
"""

from __future__ import annotations

import argparse
import json
import sys
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import holmes_pilot, log_table_eval
from scripts import log_count_repro as pinned
from scripts import log_window_repro as window
from triage import remediate, route_prompt
from triage.kube import KubeResult

DELAYS = (1, 2, 99, 100, 101, 179, 180, 999, 1000)
START = window._at(0)
SCENARIO = {"symptom": "购物车操作有时很慢，请检查。"}


def _extra(at, route, ms):
    method, path = route.split()
    # A fixed identifier per position. Only the two durations move.
    row = {
        "http.req.id": f"synthetic-extra-{at}",
        "http.req.method": method,
        "http.req.path": path,
        "http.resp.bytes": 0,
        "http.resp.status": 302 if method == "POST" else 200,
        "http.resp.took_ms": ms,
        "message": "request complete",
        "session": f"synthetic-extra-{at}",
        "severity": "debug",
        "timestamp": window._at(at),
    }
    return pinned._parse(at, json.dumps(row, sort_keys=True, separators=(",", ":")))


def _inputs(cart, home, *, interior=False):
    rows = pinned._rows(cart)
    rows.append(_extra(350, "GET /", home))
    if interior:
        rows.extend([_extra(600, "GET /", 1), _extra(650, "POST /cart", 99), _extra(700, "GET /", 99)])
    return sorted(rows, key=lambda r: r.at)


def _monitor(rows, counts):
    calls = []

    def fetch(args, timeout):
        # The existing monitor reads complete lines since its start time.
        calls.append((args, timeout))
        body = "\n".join(r.text for r in rows if 0 <= r.at <= 1000)
        return KubeResult(True, body)

    world = SimpleNamespace(_run=fetch)
    bounds = {"min_seconds": 15, "max_seconds": 15, "sleep": lambda _: None}
    if counts:
        stats, _, snap = route_prompt.observe(world, START, **bounds)
    else:
        stats = remediate.observe(world, START, **bounds)
        snap = None
    return stats, snap, calls


def _case(api, rows, counter):
    stats, _, plain_calls = _monitor(rows, False)
    again, snap, extra_calls = _monitor(rows, True)
    if not snap or stats != again or plain_calls != extra_calls:
        raise ValueError("counter changed acquisition")
    original = holmes_pilot.build_prompt(SCENARIO, "boutique", "prod", stats, "v4")
    extended = original + "\n\n" + route_prompt.section(stats, snap)
    replies = tuple(pinned._query(api, rows, name, 1)[0] for name in pinned.QUERIES)
    observed = snap["routes"]["POST /cart"]
    timings = [r.ms for r in rows if r.path == "/cart" and r.method == "POST" and 0 <= r.at <= 1000]
    truth = {
        "n": len(timings),
        "min_ms": min(timings),
        "max_ms": max(timings),
        "eq100": timings.count(100),
        "gt100": sum(t > 100 for t in timings),
        "ge180": sum(t >= 180 for t in timings),
        "ge1000": sum(t >= 1000 for t in timings),
    }
    if any(observed[key] != val for key, val in truth.items()):
        raise ValueError("route counter disagrees with synthetic observations")
    return {
        "original": original,
        "extended": extended,
        "replies": replies,
        "timings": timings,
        "counts": truth,
        "requests": stats["requests"],
        "polls": len(plain_calls),
        "extra_bytes": len(extended.encode()) - len(original.encode()),
        "extra_tokens": counter(extended) - counter(original) if counter else None,
    }


def _check(left, right):
    if left["original"] != right["original"] or left["timings"] == right["timings"]:
        raise ValueError("expected different hidden durations and identical base prompts")
    return {
        "same_four_replies": left["replies"] == right["replies"],
        "same_extended": left["extended"] == right["extended"],
        "same_cart_counts": left["counts"] == right["counts"],
    }


def _cost(rows):
    sizes = [r["extra_bytes"] for r in rows]
    tokens = [r["extra_tokens"] for r in rows]
    return {
        "added_utf8_bytes": [min(sizes), max(sizes)],
        "added_prompt_tokens": None if None in tokens else [min(tokens), max(tokens)],
    }


def _request(i, route, ms, status):
    method, path = route.split()
    payload = {
        "http.req.id": f"fixture-{i}",
        "message": "request complete",
        "http.req.method": method,
        "http.req.path": path,
        "http.resp.status": status,
        "http.resp.took_ms": ms,
        "session": f"visitor-{i}",
        "timestamp": window._at(i // 10),
    }
    return SimpleNamespace(at=i // 10, text=json.dumps(payload))


def _overlap():
    variants = []
    for fast, slow in ((1, 250), (250, 1)):
        rows = [
            _request(1, "POST /cart", fast, 302),
            _request(2, "POST /cart", slow, 500),
            _request(3, "GET /cart", slow, 200),
            _request(4, "GET /cart", fast, 500),
        ]
        stats, snap, _ = _monitor(rows, True)
        counts = snap["routes"]
        rest = {
            route: {key: value for key, value in row.items() if key != "ge180_5xx"}
            for route, row in counts.items()
        }
        variants.append((stats, rest, counts["POST /cart"]["ge180_5xx"], route_prompt.section(stats, snap)))
    if variants[0][:2] != variants[1][:2] or variants[0][3] == variants[1][3]:
        raise ValueError("expected only the joint count to distinguish the assignments")
    return {"same_baseline_and_marginals": True, "slow_5xx_on_post": [v[2] for v in variants]}


def _dense(counter):
    # Every category is populated. Shape and digit widths matter to prompt cost.
    paths = (
        "GET /",
        "GET /product/MOCK123456",
        "GET /cart",
        "POST /cart",
        "POST /cart/checkout",
        "POST /setCurrency",
        "GET /unknown",
    )
    rows = [
        _request(i, paths[i % 7], DELAYS[i % len(DELAYS)], (200, 302, 400, 500)[i % 4]) for i in range(7 * 1000)
    ]
    stats, snap, extended_calls = _monitor(rows, True)
    plain, _, calls = _monitor(rows, False)
    if (
        not snap
        or stats != plain
        or calls != extended_calls
        or not all(r["n"] == 1000 for r in snap["routes"].values())
    ):
        raise ValueError("dense observation mismatch")
    prompt = holmes_pilot.build_prompt(SCENARIO, "boutique", "prod", stats, "v4")
    text = "\n\n" + route_prompt.section(stats, snap)
    return {
        "requests": len(rows),
        "added_utf8_bytes": len(text.encode()),
        "added_prompt_tokens": counter(prompt + text) - counter(prompt) if counter else None,
    }


def reproduce(source, counter=None):
    api = window._load(source)
    trials = []
    cases = []
    for a, b in combinations(DELAYS, 2):
        left, right = (_case(api, _inputs(x, y), counter) for x, y in ((a, b), (b, a)))
        check = _check(left, right)
        if check["same_extended"] or check["same_cart_counts"]:
            raise ValueError("range difference invisible")
        cases.extend([left, right])
        trials.append({"delays": [a, b], **check})
    control = _check(*(_case(api, _inputs(x, y, interior=True), counter) for x, y in ((2, 50), (50, 2))))
    if not all(control.values()):
        raise ValueError("interior ambiguity erased")
    missing = "\n\n" + route_prompt.section({}, None)
    original = cases[0]["original"]
    return {
        "synthetic": True,
        "monitor_requests": cases[0]["requests"],
        "monitor_polls_per_run": cases[0]["polls"],
        "extra_polls": 0,
        "pairs": len(trials),
        "same_original_prompt": len(trials),
        "same_original_and_four_replies": sum(v["same_four_replies"] for v in trials),
        "same_extended": sum(v["same_extended"] for v in trials),
        "within_range_control": control,
        "overlap": _overlap(),
        "dense_example": _dense(counter),
        "counter": "local_reference" if counter else "utf8_only",
        **_cost(cases),
        "unavailable_added_tokens": counter(original + missing) - counter(original) if counter else None,
        "trials": trials,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        counter = log_table_eval.local_tokenizer(args.tokenizer) if args.tokenizer else None
        report = reproduce(args.source, counter)
        with args.out.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, indent=2, allow_nan=False)
            handle.write("\n")
    except (ImportError, OSError, ValueError) as error:
        parser.exit(
            2,
            f"Could not replay route prompts ({type(error).__name__}). Check inputs and use a new output path.\n",
        )


if __name__ == "__main__":
    main()
