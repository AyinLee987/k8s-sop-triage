"""R318. Score both stages, preserving available-at-the-time cues and unknown connections."""

from __future__ import annotations

from fractions import Fraction

from scripts import cadence_score as cadence
from scripts import jitter_sessions as trial
from scripts import probe_timing_score as prior

audit, h, need = trial.audit, trial.h, trial.need
LOCK = prior.DOC.with_name("JITTER_INPUT.json")
DOC = LOCK.with_name("JITTER.json")
INPUT = "66d639666554d54404e5b953d04deb9da99672c82f94a16dc2a7397aab6e2aee"
DIGEST = "4466a25b6414c27dfab71817619385639a984302d37393c5dbf0b8c2255f4e89"
CASES = trial.CASES


def validate(meta):
    observations = meta["observations"]
    mapping, jobs = trial.schedule(observations)
    need(mapping == meta["mapping"] and jobs == meta["order"])
    for item in observations.values():
        for view, rule in (("baseline", "before"), ("probe", "choices")):
            audit.s.source.check_rows(item[view]["rows"])
            need(audit.s.audit.choose(item[view]) == item[rule])
        for key in trial.WINDOWS:
            clock = item["clocks"][key]
            bins = item["connections"][key]
            need(clock["type"] in ("missing", "unverified", "supplement", "primary"))
            need((bins is None) == (clock["type"] in ("missing", "unverified")))
            if bins is not None:
                for name, values in bins.items():
                    c = clock["tcp"][name]
                    need(values["connect_median_ms"] == c["median_ms"])
                    need(values["unknown"] >= max(c["failed"], c["clock_uncertain"]))
        need(
            item["simple"] == audit.route(item["choices"]["slow"], item["connections"])
        )
        cues = item["cues"]
        q = item["observed"]["queries"]
        need(cues["calls"] == q["calls"] and len(cues["failed_steps"]) == q["failed"])
        failed = cues["failed_steps"]
        need(
            sorted(set(failed)) == failed and all(1 <= i <= q["calls"] for i in failed)
        )
        for note in cues["notes"]:
            returned = note["returned"]
            need(
                sorted(set(returned)) == returned
                and all(1 <= j <= q["calls"] and j not in failed for j in returned)
            )
        p = cues["front"]
        if p:
            need(1 <= p["step"] <= q["calls"] and p["step"] not in failed)


def load_inputs():
    meta = h.get(LOCK)
    need(h.digest(meta) == INPUT and meta["rule"] == trial.rules())
    need(meta["operator"] == audit.OPERATOR and meta["runner"] == audit.RUNNER)
    validate(meta)
    return meta


def signal(item):
    choice = item["simple"]
    return None if choice is None else {"path": "network", "service": "app"}[choice[1]]


def measurements(observations):
    need(CASES == cadence.source.NEW)
    by_column = {k: {} for k in ("p50", "p90", "p99", "spread", "long_share")}
    cycle = {}
    route = {}
    for i, k in enumerate(CASES):
        item = observations[k]
        cues = item["cues"]
        t = cues["ticket"]
        for key in ("p50", "p90", "p99"):
            by_column[key][k] = t[key]
        by_column["spread"][k] = t["p90"] - t["p50"]
        by_column["long_share"][k] = None
        p = cues["front"]
        if p is not None:
            samples = cadence.sequence(p)
            if p["n"] >= 170:
                by_column["long_share"][k] = Fraction(len(p["slow"]), p["n"])
            cycle[k] = {
                name: cadence.evaluate(x, cadence.SEED + 2 * i, main=name == "start")
                for name, x in samples.items()
            }
        else:
            cycle[k] = {"start": {"state": "no_page"}}
        side = signal(item)
        ok = (
            side is not None
            and item["simple"][0] == audit.fx.NAME
            and side == audit.fx.CASES[k]
        )
        route[k] = {
            "suggested": item["simple"],
            "outcome": "unresolved" if side is None else ("correct" if ok else "wrong"),
        }
    columns = {key: cadence.cue(CASES, x) for key, x in by_column.items()}
    return {
        "columns": columns,
        "separating": [k for k, v in columns.items() if v["disjoint"]],
        "incomplete": [k for k, v in columns.items() if v["disjoint"] is None],
        "cadence": cycle,
        "route": route,
    }


def transition(panels, x, y):
    return {
        k: (
            v[x]["stable"] + "_" + v[y]["stable"]
            if x in v and y in v
            else "not_available"
        )
        for k, v in panels.items()
    }


def decision(cases, m):
    """A switch from uncertain to a correct label is distinct from preventing a regression."""
    fg = transition(cases, "F", "G")
    direct = [k for k in CASES if fg[k] == "no_yes"]
    risk = prior.verdict(
        cases,
        {
            "rescues": direct,
            "lost_stability": [
                k for k, d in fg.items() if d.startswith("yes_") and d != "yes_yes"
            ],
        },
    )
    missing = [
        k
        for k in CASES
        if any(
            a not in cases[k] or cases[k][a]["missing"] for a in ("original", "F", "G")
        )
    ]
    harm = [k for k, v in fg.items() if v in ("yes_no", "yes_missing", "yes_split")]
    baseline = [k for k in direct if cases[k]["original"]["stable"] == "no"]
    prevented = [k for k in direct if cases[k]["original"]["stable"] == "yes"]
    simple = [k for k in direct if m["route"][k]["outcome"] == "correct"]
    unsafe = {
        k: risk[k] for k in ("cart_not_confirmed", "app_labelled_network", "extra")
    }
    ceiling = all(
        v.get("original", {}).get("stable") == "yes"
        and v.get("F", {}).get("stable") == "yes"
        for v in cases.values()
    )
    ok = bool(direct) and not (missing or harm or any(unsafe.values()))
    return {
        "original_to_F": transition(cases, "original", "F"),
        "original_to_G": transition(cases, "original", "G"),
        "F_to_G": fg,
        "direct": direct,
        "originally_wrong": baseline,
        "prevented": prevented,
        "rule_also_correct": simple,
        "lost_stability": harm,
        "missing": missing,
        "unsafe": unsafe,
        "readback": risk["needs_readback"],
        "ceiling": ceiling,
        "meets_pair_gate": ok,
        "expand": ok and not (ceiling or m["separating"] or m["incomplete"]),
    }


def score(meta, data):
    validate(meta)
    cases = prior.scheduled_panels(meta, data, trial.grade_order)
    m = measurements(meta["observations"])
    d = decision(cases, m)
    paired = [k for k in CASES if k not in d["missing"]]
    return {
        "cases": cases,
        "measurements": m,
        "decision": d,
        "paired": paired,
        "matched_totals": {
            a: prior.totals([cases[k][a] for k in paired])
            for a in ("original", "F", "G")
        },
        "cost": {k: prior.vote.paired.costs(data[k]) for k in ("reviews", "grades")},
    }


def recover(root):
    meta = load_inputs()
    data = trial.execute(root, meta)
    return {"input": INPUT, "data": data, "results": score(meta, data)}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["input"] == INPUT)
    need(score(load_inputs(), obj["data"]) == obj["results"])
    return obj["results"]


if __name__ == "__main__":
    print(verified()["decision"])
