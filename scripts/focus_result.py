"""R342. Keep investigation preferences descriptive. Score only explicit cause decisions."""

import re

from scripts import focus_gate as gate
from scripts import focus_sessions as s
from scripts import recovery_steps as assessed
from scripts import witness_result as prior
from scripts import witness_steps as steps

h, need = s.h, s.need
DOC = s.DOC.with_name("FOCUS_RESULTS.json")
DIGEST = "af2de9a3e66e1b3a0cfabd6ee4843a7c2f4c8d079b731e1b61f9201fc58d5cda"


def read(block, plan, names):
    part, times = block["part"], block["seconds"]
    need(
        part["seal"] == plan["seal"]
        and h.encode(part["jobs"]) == h.encode(plan["jobs"])
    )
    need(
        list(times) == list(part["jobs"])
        and all(type(x) in (int, float) and x >= 0 for x in times.values())
    )
    answers = {}
    order = {}
    for (key, form), z in s.previous.lock.audit.marks(part):
        need(form in s.FORMS)
        arm = form[0]
        group = answers.setdefault(key, {})
        need(arm not in group)
        if arm == "D":
            order[key] = "inspect" if form == "DI" else "cause"
        if z is not None:
            schema = s.shape(names, form)
            need(
                set(z) == (set(schema["required"]) - {"evidence"}) | {"sha", "ordered"}
            )
            need(type(z["ordered"]) is bool and re.fullmatch("[a-f0-9]{64}", z["sha"]))
            for f, prop in schema["properties"].items():
                if "enum" in prop:
                    need(z[f] in prop["enum"])
        group[arm] = z
    need(
        answers.keys() == order.keys()
        and all(set(row) == set(s.ARMS) for row in answers.values())
    )
    return answers, order


def implied(row, pick):
    if pick is None or pick == "unknown":
        return pick
    return steps.truth({**row, "target": pick})


def matched(left, right):
    shared = sorted(
        k
        for k, v in left.items()
        if v not in (None, "unknown") and right[k] not in (None, "unknown")
    )
    return {
        "known": len(shared),
        "different": [k for k in shared if left[k] != right[k]],
    }


def compact(data):
    return {k: v for k, v in data.items() if k != "keys"}


def arm_stats(rows, answers, arm, price):
    replies = {k: x[arm] for k, x in answers.items()}
    picks = {k: x["pick"] if x else None for k, x in replies.items()}
    reported = {k: x["wrong"] if x else None for k, x in replies.items()}
    derived = {k: implied(rows[k], v) for k, v in picks.items()}
    overlap = sorted(k for k, v in picks.items() if v == rows[k]["target"])
    approved = sorted(k for k, z in replies.items() if z and z["approve"] == "yes")
    result = {
        "overlap": overlap,
        "pick_unknown": sorted(k for k, v in picks.items() if v == "unknown"),
        "wrong_unknown": sorted(k for k, v in reported.items() if v == "unknown"),
        "ordered": sum(bool(x and x["ordered"]) for x in replies.values()),
        "missing": sorted(k for k, x in replies.items() if not x),
        "consistency": matched(derived, reported),
        "approve_other": sorted(
            k for k in approved if picks[k] not in ("unknown", rows[k]["final"])
        ),
        "approve_unknown": sorted(k for k in approved if picks[k] == "unknown"),
        "release": price,
    }
    if arm != "I":
        direct = assessed.metrics(rows, reported)
        mechanical = assessed.metrics(rows, derived)
        ok = set(direct["keys"]["exact"])
        auto = set(mechanical["keys"]["exact"])
        both = ok & set(overlap)
        result.update(
            direct=compact(direct),
            mechanical=compact(mechanical),
            direct_only=sorted(ok - auto),
            mechanical_only=sorted(auto - ok),
            joint=sorted(both),
            joint_caught=sorted(both.intersection(price["caught_keys"])),
            exact_caught=sorted(ok.intersection(price["caught_keys"])),
            right_source_wrong_stage=sorted(set(overlap) - ok),
            right_stage_wrong_source=sorted(ok - set(overlap)),
        )
    return result


def layer(rows, answers, order, masked):
    comparison = gate.evaluate(rows, answers, order)
    # The existing cost function takes three arms and treats each vote independently.
    mapping = dict(zip(s.ARMS, prior.cost.ARMS, strict=True))
    votes = {
        k: {b: (v[a]["approve"] == "yes" if v[a] else None) for a, b in mapping.items()}
        for k, v in answers.items()
    }
    ledger = prior.cost.calculate(rows, votes)
    stats = {
        a: arm_stats(rows, answers, a, ledger["methods"][b]) for a, b in mapping.items()
    }
    for a in ("C", "D"):
        need(stats[a]["direct"]["exact"] == comparison["all"]["wrong"][a])
        need(stats[a]["mechanical"]["exact"] == comparison["all"]["derived"][a])

    def choices(arm, field="pick"):
        return {k: (z[arm][field] if z[arm] else None) for k, z in answers.items()}

    inspect = choices("D", "inspect")
    single = matched(choices("I"), choices("C"))
    joint = matched(inspect, choices("D"))
    simple = assessed.controls(rows, masked)
    controls = {
        k: compact(assessed.metrics(rows, v))
        for k, v in simple.items()
        if k in ("change", "operation")
    }
    return {
        "n": len(rows),
        "original": {k: ledger[k] for k in ("send", "hold", "wrong", "right")},
        "methods": stats,
        "gate": comparison,
        "controls": controls,
        "single": single,
        "dual": joint,
        "dual_inspect_overlap": sorted(
            k for k, v in inspect.items() if v == rows[k]["target"]
        ),
        "dual_inspect_unknown": sorted(k for k, v in inspect.items() if v == "unknown"),
        "replicated_switch": sorted(
            k
            for k in joint["different"]
            if k in single["different"]
            and answers[k]["I"]["pick"] == inspect[k]
            and answers[k]["C"]["pick"] == answers[k]["D"]["pick"]
        ),
    }


def data(block):
    plan = s.verified()
    meta = s.previous.lock.verified()
    answers, order = read(block, plan, meta["names"])
    rows = {
        k: {
            **x,
            "operation": meta["rules"][k[:-1]]["operation"]
            if k.endswith("T")
            else None,
        }
        for k, x in prior.cases().items()
    }
    need(answers.keys() == rows.keys() and len(rows) == 60)
    return rows, answers, order


def evaluate(block):
    rows, answers, order = data(block)
    result = {"usage": s.previous.source.cost(block)}
    for mode in ("T", "M"):

        def part(items, m=mode):
            return {k: items[k] for k in sorted(items) if k.endswith(m)}

        result[mode] = layer(part(rows), part(answers), part(order), mode == "M")
    return result


def recover(root):
    block = s.recover(root)
    return {
        "plan": s.DIGEST,
        "prior": prior.DIGEST,
        "block": block,
        "result": evaluate(block),
    }


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["plan"] == s.DIGEST
        and doc["prior"] == prior.DIGEST
    )
    need(h.encode(doc["result"]) == h.encode(evaluate(doc["block"])))
    return doc["result"]


if __name__ == "__main__":
    obj = verified()
    print(obj["usage"])
    for key in ("T", "M"):
        g = obj[key]
        print(key, g["original"], g["gate"]["gate"])
        for a, t in g["methods"].items():
            cost = t["release"]
            print(
                a,
                len(t["overlap"]),
                len(t["pick_unknown"]),
                len(t["consistency"]["different"]),
                *[
                    cost[j]
                    for j in ("caught", "blocked", "kept", "hold_right", "hold_wrong")
                ],
            )
            if a != "I":
                print(
                    "steps",
                    t["direct"]["exact"],
                    t["mechanical"]["exact"],
                    t["direct"]["terminal"],
                    "joint",
                    len(t["joint"]),
                    t["joint_caught"],
                )
        print(
            "different in single / dual / dual hit / same switch",
            len(g["single"]["different"]),
            len(g["dual"]["different"]),
            len(g["gate"]["all"]["separated"]),
            len(g["replicated_switch"]),
        )
