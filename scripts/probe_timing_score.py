"""R316. Evaluate each fresh incident once and separate method choice from connectedness."""

from __future__ import annotations

from collections import Counter

from scripts import probe_success_score as vote
from scripts import probe_timing_sessions as trial

audit, h, need = trial.audit, trial.h, trial.need
LOCK = vote.DOC.with_name("PROBE_TIMING_INPUT.json")
DOC = vote.DOC.with_name("PROBE_TIMING.json")
INPUT = "29ac4e010ebc5a766734903d3d4ddca99a5b910c083c35f0ebbc9a597088fde8"
DIGEST = "cdef658aa9960617213f4ce2a983beb74ad6039aa393a435089807c96b526db6"
PAIRINGS = (("C", "D"), ("E", "F"), ("F", "G"))


def load_inputs():
    meta = h.get(LOCK)
    need(h.digest(meta) == INPUT and meta["rule"] == trial.rules())
    need(meta["runner"] == audit.RUNNER and meta["operator"] == audit.OPERATOR)
    validate(meta)
    return meta


def validate(meta):
    observations = meta["observations"]
    mapping, jobs = trial.schedule(observations)
    need(mapping == meta["mapping"] and jobs == meta["order"])
    for item in observations.values():
        for view, rule in (("baseline", "before"), ("probe", "choices")):
            audit.s.source.check_rows(item[view]["rows"])
            need(audit.s.audit.choose(item[view]) == item[rule])
        tcp = item["tcp"]
        kind = item["clock"]["type"]
        need(kind in {"missing", "primary", "supplement", "unverified"})
        need((tcp is None) == (kind in {"missing", "unverified"}))
        if tcp is not None:
            need(
                (item["clock"]["wrong_length"] or item["clock"]["bad_clock_gap"])
                == (kind == "supplement")
            )
            need(tcp.keys() == audit.fx.PORTS.keys())
            for x in tcp.values():
                need(0 <= x["clock_uncertain"] <= audit.meter.N)
                need(0 <= x["slow"] <= x["success"] <= audit.meter.N)
                need(x["failed"] == audit.meter.N - x["success"])
                need((x["success"] == 0) == (x["median_ms"] is None))
        need(audit.route(item["choices"]["slow"], tcp) == item["simple"])


def panels(meta, data):
    return scheduled_panels(meta, data, trial.grade_order)


def scheduled_panels(meta, data, grade_order):
    """Use the frozen order from the corresponding experiment."""
    mapping = meta["mapping"]
    expected = {(k, "original", 1) for k, m in mapping.items() if m}
    need(meta["order"].keys() == data["reviews"].keys())
    for j, row in data["reviews"].items():
        mark = vote.validate(row)
        if mark is not None:
            expected.add(tuple(meta["order"][j]))
    labels = {tuple(z["job"]): z["roots"] for z in data["labels"]}
    need(expected == labels.keys() and len(labels) == len(data["labels"]))
    jobs = grade_order(expected)
    need(data["jobs"] == jobs and data["grades"].keys() == jobs.keys())
    double = {k: [None, None] for k in expected}
    for j, (k, a, i, pos) in jobs.items():
        double[k, a, i][pos - 1] = vote.validate(data["grades"][j])
    out = {}
    for k, m in mapping.items():
        out[k] = {}
        if not m:
            continue
        for a, source in {"original": "original", **m}.items():
            copies = 1 if a == "original" else 2
            ids = [(k, source, i + 1) for i in range(copies)]
            pairs = [double.get(key, [None, None]) for key in ids]
            out[k][a] = describe(pairs, [labels.get(key) for key in ids])
    return out


def describe(pairs, roots):
    both = vote.paired.paired_verdicts("FL08", pairs, copies=len(pairs))
    side = vote.summarize(pairs)
    hit = audit.fx.NAME
    labels = [
        sorted({m for names, _, m in group if hit in names and m})
        if group is not None
        else None
        for group in roots
    ]
    return {
        "stable": both["success"],
        "strict": both["strict"],
        "copies": both["reports"],
        "missing": both["missing"],
        "details": side["causes"],
        "extra": side["any_extra"],
        "disagreements": side["label_disagreement"],
        "recommendation": labels,
        "network": sum(bool(x and "network" in x) for x in labels),
        "ambiguous_list": sum(x is None or len(x) != 1 for x in labels),
        "wrong_mechanism_votes": sum(
            bool(v and v["causes"][1][1] == "错") for pair in pairs for v in pair
        ),
    }


def comparison(panels, mapping, x, y):
    status = {}
    for k, d in panels.items():
        if x not in d or y not in d:
            status[k] = "not_available"
        elif mapping[k][x] == mapping[k][y]:
            status[k] = "same_input"
        else:
            status[k] = d[x]["stable"] + "_" + d[y]["stable"]
    return {
        "results": status,
        "rescues": [k for k, v in status.items() if v == "no_yes"],
        "regressions": [k for k, v in status.items() if v == "yes_no"],
        "lost_stability": [
            k for k, v in status.items() if v in ("yes_no", "yes_split", "yes_missing")
        ],
        "no_opportunity": [k for k, v in status.items() if v.startswith("yes_")],
    }


def verdict(cases, change):
    gains = {
        g: [k for k in change["rescues"] if audit.fx.CASES[k] == g]
        for g in ("app", "network")
    }
    incomplete = []
    cart = []
    extras = []
    false_network = []
    inspect = []
    for k in trial.CASES:
        if not all(a in cases[k] and not cases[k][a]["missing"] for a in ("F", "G")):
            incomplete.append(k)
        if "G" not in cases[k]:
            continue
        g = cases[k]["G"]
        if g["details"][0]["credited"] != 2:
            cart.append(k)
        if g["extra"]:
            extras.append(k)
        if audit.fx.CASES[k] == "app":
            if g["network"]:
                false_network.append(k)
            if g["ambiguous_list"] or g["wrong_mechanism_votes"]:
                inspect.append(k)
    return {
        "direct": gains,
        "incomplete": incomplete,
        "cart_not_confirmed": cart,
        "extra": extras,
        "app_labelled_network": false_network,
        "needs_readback": inspect,
        "eligible": all(gains.values())
        and not any(
            (incomplete, cart, extras, false_network, change["lost_stability"], inspect)
        ),
    }


def totals(group):
    return {
        "stable": dict(sorted(Counter(d["stable"] for d in group).items())),
        "passes": sum(d["copies"].count("yes") for d in group),
        "copies": sum(len(d["copies"]) for d in group),
        "extra": sum(d["extra"] for d in group),
        "missing": sum(d["missing"] for d in group),
        "disagreements": sum(d["disagreements"] for d in group),
        "cart": sum(d["details"][0]["credited"] for d in group),
        "positions": sum(d["details"][1]["position"].get("对", 0) for d in group),
        "mechanisms": sum(d["details"][1]["credited"] for d in group),
        "network": sum(d["network"] for d in group),
        "noncommittal": sum(
            d["details"][1]["mechanism"].get("如实未定", 0) for d in group
        ),
    }


def separate(cases, observations):
    primary = {}
    supplemental = {}
    for k, arms in cases.items():
        entry = observations[k]
        primary[k] = dict(arms)
        if entry["clock"]["type"] == "supplement" and "G" in arms:
            g = primary[k].pop("G")
            f = arms["F"]
            supplemental[k] = {
                "F": f,
                "G": g,
                "transition": f["stable"] + "_" + g["stable"],
                "simple": entry["simple"],
            }
    return primary, supplemental


def pair_coverage(cases, meta, x, y):
    """List all four attempts. Compare totals only within complete distinct pairs."""
    status = {}
    for k, panels in cases.items():
        item = meta["observations"][k]
        if not item["observed"]["passed_to_grader"]:
            reason = "no_submission"
        elif item["access"]["leak"]:
            reason = "leak"
        elif y == "G" and item["clock"]["type"] != "primary":
            reason = "tcp_" + item["clock"]["type"]
        elif meta["mapping"][k][x] == meta["mapping"][k][y]:
            reason = "same_input"
        elif panels[x]["missing"] or panels[y]["missing"]:
            reason = "incomplete_votes"
        else:
            reason = "paired"
        status[k] = reason
    groups = {}
    for kind in ("app", "network"):
        keys = [
            k for k, v in status.items() if v == "paired" and audit.fx.CASES[k] == kind
        ]
        groups[kind] = {
            "cases": keys,
            x: totals([cases[k][x] for k in keys]),
            y: totals([cases[k][y] for k in keys]),
        }
    return {"coverage": status, "matched": groups}


def score(meta, data):
    validate(meta)
    cases, supplemental = separate(panels(meta, data), meta["observations"])
    deltas = {x + y: comparison(cases, meta["mapping"], x, y) for x, y in PAIRINGS}
    arms = ("original", *trial.ARMS)
    return {
        "cases": cases,
        "supplement_only": supplemental,
        "comparisons": deltas,
        "paired_only": {x + y: pair_coverage(cases, meta, x, y) for x, y in PAIRINGS},
        "decision": verdict(cases, deltas["FG"]),
        "by_intervention": {
            kind: {
                a: totals(
                    [
                        d[a]
                        for k, d in cases.items()
                        if a in d and audit.fx.CASES[k] == kind
                    ]
                )
                for a in arms
            }
            for kind in ("app", "network")
        },
        "simple": {
            k: v["simple"] if v["clock"]["type"] == "primary" else None
            for k, v in meta["observations"].items()
        },
        "cost": {k: vote.paired.costs(data[k]) for k in ("reviews", "grades")},
    }


def recover(root):
    meta = load_inputs()
    d = trial.execute(root, meta)
    return {"input": INPUT, "data": d, "results": score(meta, d)}


def verified():
    record = h.get(DOC)
    need(h.digest(record) == DIGEST and record["input"] == INPUT)
    need(score(load_inputs(), record["data"]) == record["results"])
    return record["results"]


if __name__ == "__main__":
    print(verified()["decision"])
