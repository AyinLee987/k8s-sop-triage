"""R173. Rank entry checks without treating a separate TCP sample as an RPC span.

The rule sees service observations only. A window is withheld for all three
policies if either lane is incomplete. Only the scorer reads the delay plan.
"""

from __future__ import annotations

from copy import deepcopy

ORDER = (None, "A", None, "B", None)
POLICIES = ("probe", "cfs", "tcp")
LIMIT_NS = 25_000_000


def require(ok):
    if not ok:
        raise ValueError("inconsistent currency probe observations")


def natural(value):
    return type(value) is int and value >= 0


def fields(data, names):
    require(type(data) is dict and data.keys() == set(names))


def validate(obs, quota):
    """Structural errors invalidate the input. Observed failures remain visible."""
    fields(obs, ("quota_m", "hits", "periods", "rpc", "tcp", "probe"))
    require(type(obs["quota_m"]) is int and obs["quota_m"] == quota)
    require(natural(obs["hits"]) and natural(obs["periods"]))
    require(obs["periods"] > 0 and obs["hits"] <= obs["periods"])
    rpc, tcp, probe = (obs[key] for key in ("rpc", "tcp", "probe"))
    fields(rpc, ("n", "failures", "late", "p50_ns", "p95_ns"))
    fields(tcp, ("n", "failures", "late", "slow25", "slow100"))
    fields(probe, ("n", "failures", "unknown", "slow25", "slow100"))
    for row in (rpc, tcp, probe):
        require(natural(row["n"]) and natural(row["failures"]))
    for row, n in ((rpc, 240), (tcp, 30)):
        require(row["n"] == n and natural(row["late"]))
        require(row["late"] <= n and row["failures"] <= n)
    if rpc["failures"]:
        require(rpc["p50_ns"] is None and rpc["p95_ns"] is None)
    else:
        require(natural(rpc["p50_ns"]) and natural(rpc["p95_ns"]))
        require(rpc["p50_ns"] <= rpc["p95_ns"])
    for row in (tcp, probe):
        require(natural(row["slow25"]) and natural(row["slow100"]))
        require(row["slow100"] <= row["slow25"] <= row["n"])
    require(natural(probe["unknown"]) and probe["unknown"] <= probe["n"])


def issues(obs):
    reasons = []
    for name in ("rpc", "tcp", "probe"):
        if obs[name]["failures"]:
            reasons.append(name + "_failures")
    for name in ("rpc", "tcp"):
        if obs[name]["late"]:
            reasons.append(name + "_late")
    if obs["probe"]["n"] < 5:
        reasons.append("probe_sparse")
    if obs["probe"]["unknown"]:
        reasons.append("probe_unknown")
    return reasons


def activated(low, stock):
    """Test both criteria on the same clean control using exact rates."""
    return (
        low["rpc"]["p95_ns"] - stock["rpc"]["p95_ns"] >= LIMIT_NS
        and low["hits"] * stock["periods"] > stock["hits"] * low["periods"]
    )


def band(row, ms):
    scaled = 5 * row[f"slow{ms}"]
    if scaled >= 4 * row["n"]:
        return "slow"
    if scaled <= row["n"]:
        return "fast"
    return "undetermined"


def judge(obs, ms):
    """Hold the business threshold fixed. Only the two timing buckets change."""
    probe = band(obs["probe"], ms)
    tcp = band(obs["tcp"], ms)
    initial = "entry" if obs["rpc"]["p95_ns"] > LIMIT_NS and probe == "slow" else "none"
    cfs = "both" if initial == "entry" and obs["hits"] else initial
    final = cfs
    if cfs == "both":
        final = {"slow": "entry", "fast": "cpu", "undetermined": "both"}[tcp]
    return {
        "probe_band": probe,
        "tcp_band": tcp,
        "throttled": obs["hits"] > 0,
        "probe": initial,
        "cfs": cfs,
        "tcp": final,
    }


def summarize(valid, active, low, ms):
    rows = []
    result = {
        "rows": rows,
        "slow_on_cpu": [],
        "restored": [],
        "new_false": [],
    }
    for policy in POLICIES:
        result[policy] = {"hits": [], "false": [], "none": [], "both": []}
    for window in valid:
        stage = window["stage"]
        target = window["delay"]
        routes = {key: judge(window[key], ms) for key in "AB"}
        rows.append({"stage": stage, "delay": target, **routes})
        if stage in active and routes[low]["probe_band"] == "slow":
            result["slow_on_cpu"].append(stage)

        # Hitting the target and also pointing to a different entry is not a hit.
        picks = {}
        for policy in POLICIES:
            chosen = {k for k in "AB" if routes[k][policy] == "entry"}
            picks[policy] = chosen
            if not chosen:
                result[policy]["none"].append(stage)
            elif chosen == {target}:
                result[policy]["hits"].append(stage)
            else:
                result[policy]["false"].append(stage)
                if len(chosen) == 2:
                    result[policy]["both"].append(stage)
        if target not in picks["cfs"] and picks["tcp"] == {target}:
            result["restored"].append(stage)
        if picks["tcp"] - picks["cfs"] - {target}:
            result["new_false"].append(stage)
    return result


def analyze(batch, windows):
    """Score one complete five-window batch. Preserve ineligible observations."""
    require(type(batch) is int and batch in (1, 2))
    require(type(windows) is list and len(windows) == len(ORDER))
    low, stock = "BA" if batch == 1 else "AB"
    valid = []
    active = []
    excluded = []
    for i, (window, delay) in enumerate(zip(windows, ORDER, strict=True), 1):
        fields(window, ("stage", "delay", "A", "B"))
        require(type(window["stage"]) is int and window["stage"] == i)
        require(window["delay"] == delay)
        for lane in "AB":
            validate(window[lane], 25 if lane == low else 200)
        blocked = {k: issues(window[k]) for k in "AB"}
        if any(blocked.values()):
            excluded.append({"stage": i, **blocked})
            continue
        valid.append(window)
        if delay is None and activated(window[low], window[stock]):
            active.append(i)
    return {
        "batch": batch,
        "windows": deepcopy(windows),
        "activated": active,
        "excluded": excluded,
        "stop": batch == 1 and not active,
        "bands": {str(ms): summarize(valid, active, low, ms) for ms in (25, 100)},
    }


def combine(first, second):
    """Validate the two batch reports and apply only the primary 25 ms gate."""
    blockers = []
    for i, report in enumerate((first, second), 1):
        require(type(report) is dict and "windows" in report)
        expected = analyze(i, report["windows"])
        require(expected == report)
        scores = expected["bands"]["25"]
        if len(expected["activated"]) < 2:
            blockers.append([i, "cpu_not_repeated"])
        if not scores["restored"]:
            blockers.append([i, "no_entry_recovered"])
        if scores["new_false"]:
            blockers.append([i, "additional_false_entry"])
    return {"passed": not blockers, "blockers": blockers}
