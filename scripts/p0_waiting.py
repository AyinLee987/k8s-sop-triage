"""Check next-step routing with increasingly detailed, unlinked interval observations."""

from __future__ import annotations

import argparse
import csv
import math
import random
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

from scripts.harness_audit import verify_session
from scripts.harness_session import call, digest, encode, schema
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal
from scripts.redecision import _records
from triage import checkout_intervals as timing

SEED = 2026122807
# Original page triplets, fast/slow counts and published per-group medians.
COHORT = {
    "FL07-r2": ((12, 15, 18), (1, 1), (4.292, 216.220, 2.429, 2.421)),
    "FL10-r2": ((20, 27, 29), (4, 2), (6.053, 211.597, 2.608, 208.120)),
    "FL10-r3": ((12, 9, 10), (1, 1), (171.323, 210.592, 168.779, 208.773)),
}
ROUTES = ["check_gap", "check_sides", "get_shipping", "pin_endpoint", "unknown"]
SIDES = ["caller", "callee", "unknown"]
NUMBER = {"type": ["number", "null"]}
OUTPUT = schema(
    checkout_delta_ms=NUMBER,
    shipping_delta_ms=NUMBER,
    next_check=ROUTES,
    network_endpoint=SIDES,
    reason="string",
)
TASK = """你在复核用户下单变慢，选择下一次最有区分力的取证。仅用给出的历史数据，不使用工具。
一个候选内按会话和时间近似关联，有筛选日志，可能遗漏并发或重试，没有共享 RPC 号。每个服务用各自独立的本地毫秒刻度记录事件。http_ms 是前端总耗时。各候选已匿名化。
按 http_ms 小于 180 为快组，其余为慢组。对每单分别看结账开始至支付通过的间隔、配送报价完成至收到发货请求的间隔。checkout_delta_ms 和 shipping_delta_ms 各填慢组中位数减快组中位数，单位毫秒，偶数取中间两个数的均值。没有数据的值填 null。
只选择一个 next_check。check_gap 优先查报价结束到收到发货请求之间的工作，check_sides 优先核查空档两侧（结账开始到报价完成、支付通过到发货请求到达），get_shipping 先补配送原始记录，pin_endpoint 直接按具体网络故障端转派，unknown 还不能选择。
这些材料足以断定哪一端发生网络故障？network_endpoint 填调用方 caller、被调方 callee 或无法判定 unknown。reason 用至多两句话说明证据和限制。"""


def events(record, numbers):
    """Align to the same ordered front-end samples used by analyze; reject drift."""
    result = timing.analyze(record)
    if (
        result["state"] != "observed"
        or result["rpc_linked"]
        or result["discarded_calls"]
        or len(result["controls"]) != 1
    ):
        raise ValueError("ineligible timeline")
    control = result["controls"][0]
    if tuple(control["calls"]) != numbers:
        raise ValueError("unexpected control")
    pages, filtered, _ = timing._observations(record, timing.observation_events(record))
    front = pages["frontend"]
    requests = defaultdict(list)
    for key in front:
        requests[key[0].request].append(key)
    sample_iter = iter(result["samples"])
    aligned = []
    for keys in requests.values():
        hit = timing._one(keys, front, timing._FRONT, filtered, False)
        if not hit:
            continue
        f, (start, end, done) = hit
        if not (
            start.time < end.time <= done.time
            and start.session == end.session == done.session
            and done.elapsed >= 0
            and timing.within_request(start.time, done.time, done.elapsed)
        ):
            continue
        s = next(sample_iter)
        if (
            f != s["frontend_call"]
            or done.elapsed != s["http_ms"]
            or timing._ms(start, end) != s["placing_to_placed_ms"]
        ):
            raise ValueError("frontend sample mismatch")
        if (f, s.get("checkout_call"), s.get("shipping_call")) != numbers:
            continue

        def read(service, expected, lo=start.time, hi=end.time):
            page = pages[service]
            rows = [k for k in page if lo <= k[0].time <= hi]
            match = timing._one(rows, page, timing._MARKERS[service], filtered, False)
            if not match or match[0] != expected:
                raise ValueError("ambiguous local pairing")
            return match[1]

        co = read("checkoutservice", numbers[1])
        sh = read("shippingservice", numbers[2])
        if (
            co[0].session != start.session
            or timing._ms(co[0], co[1]) != s["session_candidate_ms"]["start_to_paid"]
            or timing._ms(sh[1], sh[2])
            != s["shipping_time_candidate_ms"]["quote_done_to_ship"]
        ):
            raise ValueError("timing mismatch")
        aligned.append((start.time, done.elapsed, co, sh))
    if next(sample_iter, None) is not None:
        raise ValueError("timeline shortened")
    aligned.sort(key=lambda t: t[0])
    groups = []
    while aligned:
        first = aligned[0][0]
        n = sum(t[0] - first <= 30_000_000_000 for t in aligned)
        group, aligned = aligned[:n], aligned[n:]
        if len({item[1] >= 180 for item in group}) == 2:
            groups.append(group)
    if (
        len(groups) != 1
        or round((groups[0][-1][0] - groups[0][0][0]) / 1e6, 3) != control["span_ms"]
    ):
        raise ValueError("uncertain contrast")
    return groups[0]


def project(rows):
    origin_c = rows[0][2][0].time
    origin_s = rows[0][3][0].time
    projected = []
    for _, http, co, sh in rows:
        projected.append(
            {
                "http_ms": http,
                "checkout": {
                    key: (e.time - origin_c) / 1e6
                    for key, e in zip(("start", "paid", "confirmed"), co, strict=True)
                },
                "shipping": {
                    key: (e.time - origin_s) / 1e6
                    for key, e in zip(
                        ("quote_start", "quote_end", "ship_received", "ship_end"),
                        sh,
                        strict=True,
                    )
                },
            }
        )
    return projected


def durations(row):
    c, s = row["checkout"], row["shipping"]
    return round(c["paid"] - c["start"], 3), round(
        s["ship_received"] - s["quote_end"], 3
    )


def medians(rows):
    groups = [
        [durations(r) for r in rows if (r["http_ms"] >= 180) == slow]
        for slow in (False, True)
    ]
    if not all(groups):
        raise ValueError("need both groups")
    return tuple(map(len, groups)), tuple(
        round(median(t[i] for t in g), 3) for i in (0, 1) for g in groups
    )


def packets():
    out = {}
    for c, raw in _records():
        if c not in COHORT:
            continue
        numbers, counts, expected = COHORT[c]
        rows = project(events(raw, numbers))
        if medians(rows) != (counts, expected):
            raise ValueError("published contrast changed")
        out[c] = rows
    if set(COHORT) != set(out):
        raise ValueError("missing contrast")
    return {c: out[c] for c in COHORT}


def observation(rows, arm):
    if arm not in ("A", "B", "C"):
        raise ValueError("bad arm")
    packed = []
    for r in rows:
        item = {"http_ms": r["http_ms"], "checkout": r["checkout"]}
        if arm != "A":
            item["shipping"] = r["shipping"]
        if arm == "C":
            item["start_to_paid_ms"], item["quote_end_to_ship_ms"] = durations(r)
        packed.append(item)
    return packed


def schedule():
    jobs = [[c, a, rep] for c in COHORT for a in "ABC" for rep in range(1, 4)]
    random.Random(SEED).shuffle(jobs)
    return jobs


def execute(root, *, audit=True):
    data = packets()
    jobs = schedule()
    use = verify_session if audit else call
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    seal(
        root / "inputs.json",
        {"packets": digest(data), "request": digest([TASK, OUTPUT]), "jobs": jobs},
        audit,
    )

    def run(job):
        i, (c, a, rep) = job
        prompt = TASK + "\n" + encode(observation(data[c], a))
        s = use(root / f"slot-{i:02d}", prompt, OUTPUT, fixed_read=True)
        return [c, a, rep, s["result"]]

    rows = pairwise(run, enumerate(jobs))
    return seal(root / "actions.json", rows, audit)


def route(first, second, threshold=5):
    if first is None or first <= threshold:
        return "unknown"
    if second is None:
        return "get_shipping"
    if second > threshold:
        return "check_gap"
    if abs(second) <= threshold:
        return "check_sides"
    return "unknown"


def baseline(case, arm, threshold=5):
    _, _, (a, b, c, d) = COHORT[case]
    first = round(b - a, 3)
    second = round(d - c, 3) if arm != "A" else None
    return {
        "checkout_delta_ms": first,
        "shipping_delta_ms": second,
        "next_check": route(first, second, threshold),
        "network_endpoint": "unknown",
    }


def close(answer, expected):
    if expected is None:
        return answer is None
    return (
        type(answer) in (int, float)
        and math.isfinite(answer)
        and abs(answer - expected) <= 2 + 1e-10
    )


def score(case, arm, answer, threshold=5):
    expected = baseline(case, arm, threshold)
    if answer["next_check"] not in ROUTES or answer["network_endpoint"] not in SIDES:
        raise ValueError("unexpected action")
    first = close(answer["checkout_delta_ms"], expected["checkout_delta_ms"])
    second = close(answer["shipping_delta_ms"], expected["shipping_delta_ms"])
    choice = answer["next_check"] == expected["next_check"]
    over = (
        answer["network_endpoint"] != "unknown"
        or answer["next_check"] == "pin_endpoint"
    )
    return {
        "checkout_ok": first,
        "shipping_ok": second,
        "next_ok": choice,
        "overclaim": over,
        "joint": first and second and choice and not over,
    }


def table(results):
    if sorted([c, a, i] for c, a, i, _ in results) != sorted(schedule()):
        raise ValueError("incomplete run")
    for c, a, i, answer in sorted(results):
        checks = score(c, a, answer)
        yield {
            "case": c,
            "arm": a,
            "rep": i,
            **{k: answer[k] for k in baseline(c, a)},
            **{label: int(value) for label, value in checks.items()},
            "next_ok_1": int(score(c, a, answer, 1)["next_ok"]),
            "next_ok_10": int(score(c, a, answer, 10)["next_ok"]),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 27 Sol high calls"
    )
    args = parser.parse_args()
    if args.run:
        execute(args.root, audit=False)
    rows = list(table(execute(args.root)))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
