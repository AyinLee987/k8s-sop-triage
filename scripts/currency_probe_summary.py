"""R173. Summarize tail breadth and compare all three checks to the original rule."""

from scripts import currency_probe_replay as replay

require = replay.require
h = replay.h
MS = replay.client.MS
ORDER = ("stock", "quota", "entry", "joint")


def arm(obs, delayed):
    return {
        (200, False): "stock",
        (25, False): "quota",
        (200, True): "entry",
        (25, True): "joint",
    }[obs["quota_m"], delayed]


def trace(batch, win, raw, side, eligible):
    obs = win[side]
    rpc = [r for r in raw["traffic"] if r[0] == side and r[1] and r[2]]
    slow = [r for r in rpc if r[-1] and r[3] > 25 * MS]
    quota, leaf, pod, period = raw["quotas"][side]
    require(leaf == pod and quota == obs["quota_m"])
    return {
        "batch": batch,
        "window": win["stage"],
        "side": side,
        "type": arm(obs, win["delay"] == side),
        "eligible": eligible,
        "declared_limit_m": quota,
        "cpu_max_m": leaf * 1000 // period,
        "p50_ns": obs["rpc"]["p50_ns"],
        "p95_ns": obs["rpc"]["p95_ns"],
        "rpc_slow": len(slow),
        "bursts": len({r[1] for r in slow}),
        "hits": obs["hits"],
        "periods": obs["periods"],
        "probe": obs["probe"],
        "tcp": obs["tcp"],
        "rpc": obs["rpc"],
    }


def group(rows, kind):
    all_rows = [r for r in rows if r["type"] == kind]
    values = [r for r in all_rows if r["eligible"]]
    out = {"scheduled": len(all_rows), "included": len(values)}
    for name in ("p50_ns", "p95_ns"):
        samples = [r[name] for r in values]
        out[name] = [min(samples), max(samples)] if samples else []
    for name in ("hits", "periods", "rpc_slow", "bursts"):
        out[name] = sum(r[name] for r in values)
    for method in ("probe", "tcp", "rpc"):
        fields = ["n"] if method == "rpc" else ["n", "slow25", "slow100"]
        out[method] = {k: sum(r[method][k] for r in values) for k in fields}
    return out


def comparison(reports, ms):
    """Distinguish correcting a weak CPU filter from beating probe-only priority."""
    outcome = {}
    for policy in replay.scoring.POLICIES:
        outcome[policy] = {
            k: [
                [r["batch"], w] for r in reports for w in r["bands"][str(ms)][policy][k]
            ]
            for k in ("hits", "false", "none", "both")
        }
    first, last = outcome["probe"], outcome["tcp"]
    for key in ("hits", "false"):
        outcome[key + "_added"] = [w for w in last[key] if w not in first[key]]
        outcome[key + "_removed"] = [w for w in first[key] if w not in last[key]]
    return outcome


def summarize(data):
    require(type(data) is list and len(data) in (1, 2))
    rows = []
    reports = []
    for i, raw in enumerate(data, 1):
        report = replay.replay(i, raw)
        reports.append(report)
        excluded = {r["stage"] for r in report["excluded"]}
        for win, entry in zip(report["windows"], raw, strict=True):
            rows.extend(
                trace(i, win, entry, side, win["stage"] not in excluded)
                for side in "AB"
            )
    require(len(reports) == 1 or not reports[0]["stop"])
    return {
        "rows": rows,
        "groups": {k: group(rows, k) for k in ORDER},
        "policies": {str(ms): comparison(reports, ms) for ms in (25, 100)},
        "cpu_examples": [r["activated"] for r in reports],
        "excluded": [r["excluded"] for r in reports],
        "gate": replay.scoring.combine(*reports)
        if len(reports) == 2
        else {"early_stop": reports[0]["stop"]},
    }


if __name__ == "__main__":
    print(h.encode(summarize(h.get(replay.FILE))))
