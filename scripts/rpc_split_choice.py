"""R328. Score paired continuations of one registered action, without grading prose."""

from collections import Counter
from math import isfinite

from experiments.business import rpc_split_fixture as fixture
from triage.boutique import SERVICES
from triage.redecision import require

TOOLS = ("none", "tcp", "total", "split")
ARMS = ("first", *TOOLS, "free")
RULES = ("always_service", "tcp", "split")
REPS = ("1", "2")
AXES = ("side", "part", "joint")
STATES = ("correct", "wrong", "undecided", "missing", "na")
PARTS = fixture.PARTS[1:]
CART = "cartservice"


def _validate(row):
    require(type(row) is dict and row.keys() == {"first", *TOOLS})
    for arm, record in row.items():
        if record is None:
            continue
        fields = {"side", "part", "parallel"}
        if arm == "first":
            fields.add("tool")
        require(type(record) is dict and record.keys() == fields)
        require(record["side"] in ("service", "path", "undecided"))
        require(record["part"] in (*PARTS, "undecided"))
        parallel = record["parallel"]
        require(type(parallel) is str and (parallel == "none" or parallel in SERVICES))
        if arm == "first":
            require(record["tool"] in TOOLS)


def _status(value, target):
    if target is None:
        return "na"
    if value is None:
        return "missing"
    if value == "undecided":
        return "undecided"
    return "correct" if value == target else "wrong"


def _grade(expected, side, part, parallel=None):
    network = expected == "network"
    direction = _status(side, "path" if network else "service")
    segment = _status(
        part, None if network else "before" if expected == "shared" else expected
    )
    # An explicit error in either required field cannot be repaired by abstaining
    # on the other. Network cases have no reference handler segment.
    joint = next(
        (s for s in ("missing", "wrong", "undecided") if s in (direction, segment)),
        "correct",
    )
    return {"side": direction, "part": segment, "joint": joint, "parallel": parallel}


def _run(row, expected):
    _validate(row)
    tool = row["first"]["tool"] if row["first"] else None
    # Reuse the actual continuation. A failed or absent branch is never a retry.
    records = {**row, "free": row[tool] if tool else None}
    return tool, {
        key: _grade(expected, r["side"], r["part"], r["parallel"])
        if r
        else _grade(expected, None, None)
        for key, r in records.items()
    }


def _segment(timing):
    if timing is None:
        return None
    require(type(timing) is dict and timing.keys() == set(fixture.PARTS))
    n = timing["total"]["n"]
    require(type(n) is int and n >= 0)
    for row in timing.values():
        require(type(row["n"]) is int and row["n"] == n)
        require(type(row["slow"]) is int and 0 <= row["slow"] <= n)
        m = row["median_ms"]
        require((m is None) == (n == 0))
        if m is not None:
            require(type(m) in (int, float) and isfinite(m) and m >= 0)
    if n < 30:
        return None
    medians = {k: timing[k]["median_ms"] for k in PARTS}
    for key, ms in medians.items():
        if ms > 150 and all(v <= 20 for k, v in medians.items() if k != key):
            return key
    return "undecided"


def _rules(page, expected):
    route = page["route"]
    tcp = "undecided"
    if route is not None:
        require(type(route) is list and len(route) == 2)
        require(route[0] in fixture.PORTS and route[1] in ("service", "path"))
        if route[0] == fixture.NAME:
            tcp = route[1]
    part = _segment(page["timing"])
    split = None
    if part is not None:
        split = "service" if part in ("before", "after") else "undecided"
    proposals = {
        "always_service": ("service", "undecided"),
        "tcp": (tcp, "undecided"),
        "split": (split, part),
    }
    return {
        name: {
            **_grade(expected, side, segment),
            "choice": {"side": side, "part": segment},
        }
        for name, (side, segment) in proposals.items()
    }


def _counts(rows, *, rules=False):
    result = {"n": len(rows)}
    for axis in AXES:
        values = Counter(r[axis] for r in rows)
        result[axis] = {s: values[s] for s in STATES}
    if not rules:
        attention = Counter(r["parallel"] for r in rows)
        result["cart"] = attention[CART]
        result["other"] = {
            k: n for k, n in attention.items() if k not in (CART, "none", None)
        }
    return result


def _arms(runs):
    return {a: _counts([r[a] for r in runs.values()]) for a in ARMS}


def _change(runs, before, after):
    pairs = [(k, r[before], r[after]) for k, r in runs.items()]
    result = {
        "n": len(pairs),
        "paired": sum("missing" not in (a["joint"], b["joint"]) for _, a, b in pairs),
    }
    for axis in AXES:
        counts = Counter((a[axis], b[axis]) for _, a, b in pairs)
        result[axis] = {
            f"{x}_to_{y}": counts[x, y]
            for x, y in (
                ("wrong", "correct"),
                ("undecided", "correct"),
                ("correct", "wrong"),
                ("correct", "undecided"),
                ("correct", "missing"),
            )
        }
    result["rescued"] = []
    result["lost_items"] = []
    kept = added = lost = missing = 0
    new = Counter()
    for key, a, b in pairs:
        if a["joint"] in ("wrong", "undecided") and b["joint"] == "correct":
            result["rescued"].append(list(key))
        if a["parallel"] == CART and b["parallel"] is None:
            missing += 1
        if "missing" in (a["joint"], b["joint"]):
            continue
        for axis in ("side", "part"):
            if a[axis] == "correct" and b[axis] != "correct":
                result["lost_items"].append([*key, axis])
        if a["parallel"] == CART:
            if b["parallel"] == CART:
                kept += 1
            else:
                lost += 1
                result["lost_items"].append([*key, "cart"])
        elif b["parallel"] == CART:
            added += 1
        if b["parallel"] not in (a["parallel"], CART, "none"):
            new[b["parallel"]] += 1
    result["cart"] = {"kept": kept, "added": added, "lost": lost, "missing": missing}
    result["new_targets"] = dict(new)
    return result


def _decision(cases, changes):
    primary = [
        k for k, case in cases.items() if case["expected"] in ("before", "after")
    ]
    gains = [key for key in changes["total_to_split"]["rescued"] if key[0] in primary]
    replacements = changes["free_to_split"]["rescued"]

    def covered(keys):
        if not keys:
            return None
        return all(cases[k]["rules"]["split"]["joint"] == "correct" for k, _ in keys)

    extra = all(cases[k]["gate"]["met"] for k in primary)
    losses = {k: d["lost_items"] for k, d in changes.items() if d["lost_items"]}
    missing = [
        [k, rep, arm]
        for k, case in cases.items()
        for rep, slots in case["runs"].items()
        for arm in ("first", *TOOLS)
        if slots[arm]["joint"] == "missing"
    ]
    unmeasured_free = [
        [k, rep, tool]
        for k, case in cases.items()
        for rep, tool in zip(REPS, case["tools"], strict=True)
        if case["runs"][rep]["free"]["joint"] == "missing"
    ]
    return {
        "primary": primary,
        "extra_value": extra,
        "gains": gains,
        "rule_covers_gains": covered(gains),
        "replacement_gains": replacements,
        "rule_covers_replacements": covered(replacements),
        "losses": losses,
        "missing": missing,
        "unmeasured_free": unmeasured_free,
        "consider_validation": extra
        and not losses
        and not missing
        and covered(gains) is False,
        "auto_adopt": False,
    }


def score(rows, pages, expected):
    """Keep all eight registration slots. Each deterministic rule gets one vote per case."""
    require(
        expected == fixture.CASES and rows.keys() == pages.keys() == expected.keys()
    )
    cases = {}
    runs = {}
    choices = Counter()
    for k in fixture.CASES:
        require(rows[k].keys() == set(REPS))
        mode = expected[k]
        tools, slots = [], {}
        for i in REPS:
            tool, slots[i] = _run(rows[k][i], mode)
            tools.append(tool)
            choices[tool or "missing"] += 1
            runs[k, i] = slots[i]
        rules = _rules(pages[k], mode)
        primary = mode in ("before", "after")
        stable = all(row["split"]["joint"] == "correct" for row in slots.values())
        better = sum(
            row["total"]["joint"] in ("wrong", "undecided")
            and row["split"]["joint"] == "correct"
            for row in slots.values()
        )
        complete = (
            all(
                row[a]["joint"] != "missing"
                for row in slots.values()
                for a in ("first", "total", "split")
            )
            and rules["split"]["joint"] != "missing"
        )
        cases[k] = {
            "expected": mode,
            "runs": slots,
            "tools": tools,
            "arms": _arms(slots),
            "rules": rules,
            "gate": {
                "stable_split": stable,
                "better_than_total": better,
                "complete": complete,
                "met": bool(stable and better and complete) if primary else None,
            },
        }
    changes = {
        f"{a}_to_{b}": _change(runs, a, b)
        for a, targets in (
            ("first", (*TOOLS, "free")),
            ("none", ("tcp", "total", "split", "free")),
            ("free", ("tcp", "total", "split")),
            ("tcp", ("split",)),
            ("total", ("split",)),
        )
        for b in targets
    }
    return {
        "cases": cases,
        "tools": {k: choices[k] for k in (*TOOLS, "missing")},
        "arms": _arms(runs),
        "changes": changes,
        "rules": {
            rule: _counts([v["rules"][rule] for v in cases.values()], rules=True)
            for rule in RULES
        },
        "decision": _decision(cases, changes),
    }
