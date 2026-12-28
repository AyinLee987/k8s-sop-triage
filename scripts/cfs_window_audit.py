"""Clock coverage in the original, paired v4 learning and validation archives.

The printed Pod endpoints are real. The end of the user summary is an
approximation. Never transfer Pod times to a separately collected container.
"""

from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from scripts.harness_session import get
from scripts.secondary_review import AUTHORS, read_ticket, verify_bytes

CASES = tuple(
    f"{prefix}{i:02d}" for prefix, n in (("FL", 10), ("FV", 8)) for i in range(1, n + 1)
)
_UNMATCHED = "各计数序列的采样端点不一致"
_FIELDS = {"revision", "cpu_m", "throttled", "throttled_share", "coverage", "issues"}
_OBS = {
    "since",
    "seconds",
    "requests",
    "slow_180ms",
    "share_slow",
    "p50_ms",
    "p90_ms",
    "p99_ms",
    "http_500",
    "duplicate_requests",
    "invalid_requests",
    "checkout_attempts",
    "checkout_succeeded",
    "checkout_failed",
    "checkout_p50_ms",
    "home_get_2xx",
    "home_get_4xx",
    "home_get_5xx",
    "cart_get_2xx",
    "cart_get_4xx",
    "cart_get_5xx",
    "checkout_5xx",
    "other_4xx",
    "slow_non_error",
    "card_rejected",
    "legacy_card_rejected",
    "traffic_scope",
    "summary_revision",
    "observation_revision",
    "seconds_basis",
    "excluded_health_lines",
    "resolved",
}


def require(ok):
    if not ok:
        raise ValueError("inconsistent archived observation")


def stamp(text):
    require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{3})?Z", text))
    return datetime.fromisoformat(text)


def window(ticket, obs):
    require(
        set(obs) == _OBS
        and all(type(x) in (int, float, str, bool, type(None)) for x in obs.values())
        and obs["seconds_basis"] == "since"
        and obs["observation_revision"] == "frontend-v5"
        and obs["summary_revision"] == "http-v4"
    )
    seconds = obs["seconds"]
    require(type(seconds) is int and seconds > 0 and obs["requests"] > 0)
    require(f"工单用户采样的起点 {obs['since']}，" in ticket)
    require(f"约 {seconds} 秒，计入用户侧的前端请求共 {obs['requests']} 个" in ticket)
    return stamp(obs["since"]), seconds


def parse_pods(ticket):
    lines = ticket.splitlines()
    headers = [i for i, l in enumerate(lines) if l.startswith("| Pod |")]
    require(len(headers) == 1)
    index = headers[0]
    require(lines[index + 1].startswith("|---"))
    pods = []
    for line in lines[index + 2 :]:
        if not line.startswith("|"):
            break
        data = [v.strip() for v in line.strip("|").split("|")]
        require(len(data) == 10 and len(data[0].rsplit("-", 2)) == 3)
        count = re.fullmatch(r"(\d+)%（(\d+)/(\d+)）", data[4])
        require(count or data[4] == "-")
        ratio = None
        if count:
            pct, num, den = map(int, count.groups())
            require(
                0 <= num <= den and den > 0 and int(f"{100 * num / den:.0f}") == pct
            )
            ratio = num, den
        pods.append((data[0], ratio))
    require(pods and len({p for p, _ in pods}) == len(pods))
    spans = {}
    for line in lines:
        if not line.startswith("第 "):
            continue
        m = re.fullmatch(r"第 ([0-9、]+) 行  (.+)", line)
        require(m)
        span = _UNMATCHED
        if m[2] != _UNMATCHED:
            pair = m[2].split(" 至 ")
            require(len(pair) == 2)
            left, right = map(stamp, pair)
            require(left < right)
            span = (left, right)
        for label in m[1].split("、"):
            n = int(label)
            require(
                1 <= n <= min(len(pods), 32)
                and n not in spans
                and pods[n - 1][1] is not None
            )
            spans[n] = span
    return [
        (name.rsplit("-", 2)[0], count, spans.get(i))
        for i, (name, count) in enumerate(pods, 1)
    ]


def overlap(span, start, seconds):
    """Return the nominal overlap and extrema of the ratio with ±0.5 s rounding."""
    if not isinstance(span, tuple):
        return None, None, None, None, None
    left, right = [(t - start).total_seconds() for t in span]
    require(left < right and seconds > 0.5)

    def common(stop):
        return max(0, min(stop, right) - max(0, left))

    # A ratio need not be monotone if a sampling boundary falls inside the
    # rounding range. Check both breakpoints as well as both ends.
    a, b = seconds - 0.5, seconds + 0.5
    stops = [t for t in (a, b, left, right) if a <= t <= b]
    ratios = [100 * common(t) / t for t in stops]
    return tuple(
        round(v, 3)
        for v in (
            right - left,
            common(seconds),
            100 * common(seconds) / seconds,
            min(ratios),
            max(ratios),
        )
    )


def container(row):
    require(set(row) == _FIELDS and row["revision"] == 2)
    c = row["coverage"]
    require(
        set(c) == {"replicas", "cpu", "cfs"}
        and all(type(x) is int for x in c.values())
        and c["replicas"] >= 1
        and c["replicas"] == c["cfs"]
    )
    x, y = map(int, row["throttled"].split("/"))
    require(0 <= x <= y)
    if y:
        require(not row["issues"] and math.isclose(row["throttled_share"], x / y))
    else:
        require(row["issues"] == ["no_periods"] and row["throttled_share"] is None)
    return x, y


def summarize(case, ticket, obs, containers, targets):
    start, seconds = window(ticket, obs)
    pods = parse_pods(ticket)
    names = Counter(n for n, _, _ in pods)
    samples = {k: container(r) for k, r in containers.items()}
    require(len(targets) <= 1 and len(pods) <= 32)
    require({k.split("/")[0] for k in samples} == set(names))
    for k, r in containers.items():
        require(names[k.split("/")[0]] == r["coverage"]["replicas"])
    sides = [k.split("/")[0] for k in samples if k.endswith("/log-shipper")]
    require(len(sides) == 1)
    side = sides[0]
    worker = samples[side + "/server"]
    logger = samples[side + "/log-shipper"]
    require(names[side] == 1)
    _, side_total, side_span = next(r for r in pods if r[0] == side)
    target = targets[0] if targets else ""
    selected = [(count, span) for n, count, span in pods if n == target]
    require(len(selected) == int(bool(target)))
    count, span = selected[0] if selected else (None, None)
    app = samples[target + "/server"] if target else None
    length, shared, share, low, high = overlap(span, start, seconds)
    return {
        "case": case,
        "requests": obs["requests"],
        "user_seconds": seconds,
        "pod_rows": len(pods),
        "pod_count": sum(pair is not None for _, pair, _ in pods),
        "pod_positive": sum(bool(pair and pair[0]) for _, pair, _ in pods),
        "pod_utc": sum(isinstance(s, tuple) for _, _, s in pods),
        "pod_mixed": sum(s == _UNMATCHED for _, _, s in pods),
        "pod_unknown": sum(s is None for _, _, s in pods),
        "container_groups": len(samples),
        "groups_with_periods": sum(y > 0 for _, y in samples.values()),
        "multiple_replicas": sum(v > 1 for v in names.values()),
        "sidecar_service": side,
        "sidecar_n": logger[0],
        "sidecar_d": logger[1],
        "neighbor_n": worker[0],
        "neighbor_d": worker[1],
        "sidecar_pod_n": side_total[0] if side_total else None,
        "sidecar_pod_d": side_total[1] if side_total else None,
        "sidecar_conflicting_endpoints": int(side_span == _UNMATCHED),
        "target": target,
        "target_pod_n": count[0] if count else None,
        "target_pod_d": count[1] if count else None,
        "pod_seconds": length,
        "intersection_seconds": shared,
        "percent": share,
        "rounding_low": low,
        "rounding_high": high,
        "app_n": app[0] if app else None,
        "app_d": app[1] if app else None,
        # Both archived schemas are closed and checked above. They have no
        # container time pairs or per-request scheduler spans.
        "app_time_available": 0 if target else None,
        "request_pause_join_available": 0 if target else None,
    }


def audit(lab):
    from triage.lifecycle import load_boutique_v4

    targets = {}
    for scenario in load_boutique_v4():
        case = scenario["id"]
        if case not in CASES:
            continue
        require(case not in targets)
        a = scenario["answer"]
        targets[case] = [
            r["object"]["name"]
            for r in [a, *a.get("also", [])]
            if r["mechanism"] == "cpu"
        ]
    rows = {}
    for r in get(lab / "roster.json"):
        c = r["case"]
        if c not in CASES:
            continue
        require(c not in rows and set(r["seats"]) == set(AUTHORS))
        scene = lab / r["slot"]
        ticket = read_ticket(scene)
        for seat in r["seats"].values():
            verify_bytes(ticket.encode(), lab / "seats" / seat / "ticket.sha")
        rows[c] = summarize(
            c,
            ticket,
            get(scene / "obs.json"),
            get(scene / "containers.json"),
            targets[c],
        )
    require(set(rows) == set(CASES))
    return [rows[c] for c in CASES]


def publish(rows, stream):
    w = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    publish(audit(parser.parse_args().lab), sys.stdout)
