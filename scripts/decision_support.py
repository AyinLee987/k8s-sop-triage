"""R438. Check whether choices appeared in visible rows before attaching the labels."""

import re
from collections import Counter

from scripts import shortcut_sources as s

h, need = s.h, s.need
DOC = s.queue.DOC.with_name("DECISION_SUPPORT.json")
DIGEST = "b4683ee1a500d5f81f120155e51d0617abdc1c0babfd73b4ec277ad59aa8af4c"
GROUPS = ("R329", "R405", "R386")
ALERTS = (
    "missing",
    "trace_absent",
    "changed",
    "database",
    "conflict",
    "change_missing",
)


def prepare(rows):
    tickets = s.prefix.verified()
    spans = s.traces.verified()
    return {
        "R329": s.queue.s.inputs(),
        "R405": {
            k: {
                "services": tickets["services"],
                "metrics": tickets["pages"][k]["metrics"],
                "trace": spans[k]["trace"],
            }
            for k in rows["R405"]
        },
        "R386": s.pilot.t.verified()["pages"],
    }


def shown(page):
    pool = set(page["services"])
    m = [
        (r["name"] if isinstance(r, dict) else r[0]).split("_", 1)[0]
        for r in page["metrics"]
    ]
    traces = [
        (r["service"], r["operation"], r["change"])
        if isinstance(r, dict)
        else (r[0], r[1], r[-1])
        for r in page["trace"]
    ]
    need(all(isinstance(x, str) and x for x in m))
    ties = [name for name, _, v in traces if v == traces[0][2]]
    top = s._leader(page["trace"], page["services"])
    return {
        "metrics": m,
        "emit": [r[0] for r in traces],
        "ops": [r[1] for r in traces],
        "meta": {
            "metric_unmapped": sorted(set(m) - pool),
            "trace_unmapped": sorted({r[0] for r in traces} - pool),
            "tie_rows": len(ties),
            "tie_names": len(set(ties)),
            "top": top,
        },
    }


def observe(a, b, page):
    p = shown(page)
    top = p["meta"]["top"]
    m = [i for i, name in enumerate(p["metrics"], 1) if name == b]
    tr = [i for i, name in enumerate(p["emit"], 1) if name == b]
    expression = re.compile(r"(?<![a-z0-9_-])" + re.escape(b) + r"(?![a-z0-9_-])", re.IGNORECASE)
    mentions = [i for i, value in enumerate(p["ops"], 1) if expression.search(value)]
    missing = not m and not tr
    alerts = {
        "missing": missing,
        "trace_absent": not tr,
        "changed": a != b,
        "database": b.endswith(("-mongo", "-mongodb", "-db")),
        "conflict": top is not None and b != top,
        "change_missing": a != b and missing,
    }
    need(tuple(alerts) == ALERTS)
    return {
        "initial": [i for i, name in enumerate(p["metrics"], 1) if name == a],
        "metric": m,
        "trace": tr,
        "mention": mentions,
        "alerts": [k for k, v in alerts.items() if v],
        "meta": p["meta"],
    }


def mistakes(a, b, service):
    return ("none", "first", "second", "both")[
        int(a != service) + 2 * int(b != service)
    ]


def score(row, observations):
    a, b, truth = row["a"], row["b"], row["truth"]
    need(row["T"] == observations["meta"]["top"])
    return {
        **observations,
        "a": a,
        "b": b,
        "truth": truth,
        "send": row["send"],
        "error": mistakes(a, b, truth),
    }


def baseline(rows, name):
    count = Counter()
    for row in rows.values():
        a, b, y = row["a"], row["b"], row["truth"]
        x = {"initial": a, "retain": b, "trace": row["meta"]["top"] or b}[name]
        pred = mistakes(a, b, x)
        exact = pred == row["error"]
        wrong = row["error"] != "none"
        count["correct"] += x == y
        count["gain"] += x == y and b != y
        count["loss"] += x != y and b == y
        count["rescued_send"] += x == y and b != y and row["send"]
        count["lost_send"] += x != y and b == y and row["send"]
        count["earliest"] += wrong and (
            pred in ("first", "both")
            and row["error"] in ("first", "both")
            or pred == row["error"]
        )
        count["exact"] += wrong and exact
        count["exact_wrong_service"] += wrong and exact and x != y
        count["false_alarm"] += not wrong and not exact
    return dict(count)


def alert_counts(rows, method=None):
    selected = [r for r in rows.values() if method is None or method in r["alerts"]]
    return {
        "budget": len(selected),
        "second_wrong": sum(r["b"] != r["truth"] for r in selected),
        "wrong_send": sum(r["send"] and r["b"] != r["truth"] for r in selected),
        "correct_send": sum(r["send"] and r["b"] == r["truth"] for r in selected),
    }


def opportunities(rows):
    doubles = {k for k, r in rows.items() if r["error"] == "both"}
    sent = {k for k, r in rows.items() if r["send"] and r["b"] != r["truth"]}
    hard = {
        k
        for k in doubles | sent
        if (rows[k]["meta"]["top"] or rows[k]["b"]) != rows[k]["truth"]
    }
    return {
        "double": sorted(doubles),
        "wrong_send": sorted(sent),
        "overlap": sorted(doubles & sent),
        "union": sorted(doubles | sent),
        "hard": sorted(hard),
        "advance": min(len(doubles), len(sent), len(hard)) >= 2,
    }


def summarize(rows):
    total = alert_counts(rows)
    alerts = {}
    for m in ALERTS:
        actual = alert_counts(rows, m)
        alerts[m] = {
            "observed": actual,
            "random": {
                k: [v * actual["budget"], len(rows)]
                for k, v in total.items()
                if k != "budget"
            },
        }
    counts = Counter()
    for row in rows.values():
        counts["initial_absent"] += not row["initial"]
        counts["mentioned_only"] += (
            not row["metric"] and not row["trace"] and bool(row["mention"])
        )
        for field in ("metric_unmapped", "trace_unmapped"):
            counts[field] += bool(row["meta"][field])
        counts["tie_rows"] += row["meta"]["tie_rows"] > 1
        counts["tie_names"] += row["meta"]["tie_names"] > 1
        counts["fallback"] += row["meta"]["top"] is None
        counts["same_both"] += row["a"] == row["b"] and row["error"] == "both"
    return {
        "totals": total,
        "audit": dict(counts),
        "errors": dict(Counter(r["error"] for r in rows.values())),
        "opportunities": opportunities(rows),
        "alerts": alerts,
        "rules": {m: baseline(rows, m) for m in ("initial", "retain", "trace")},
    }


def collect():
    inputs = s.collect()
    pages = prepare(inputs)
    groups = {}
    for group in GROUPS:
        rows = {}
        for key, row in sorted(inputs[group].items()):
            public = observe(row["a"], row["b"], pages[group][key])
            rows[key] = score(row, public)
        groups[group] = {"rows": rows, "summary": summarize(rows)}
    primary = {k: v for g in GROUPS[:2] for k, v in groups[g]["rows"].items()}
    need(len(primary) == 160 and primary.keys().isdisjoint(groups["R386"]["rows"]))
    return {"sources": s.sources(), "groups": groups, "gate": opportunities(primary)}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data


if __name__ == "__main__":
    d = verified()
    print(h.encode(d["gate"]))
    for k, g in d["groups"].items():
        print(k, h.encode(g["summary"]))
