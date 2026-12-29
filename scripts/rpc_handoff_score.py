"""R177. Summarize registrations separately from corrections and missing outcomes."""

from pathlib import Path

from scripts import crossed_rpc_results as d
from scripts import rpc_handoff_run as run
from scripts import rpc_handoffs as t

h, v, require = t.h, t.v, t.require
FILE = Path(__file__).resolve().parents[1] / "docs" / "RPC_HANDOFFS.json"
NAMES = ("首查", "另查", "具体成因已证实")
OPTIONS = (v.PRIORITIES, v.PRIORITIES[:4] + ["无", "未定"], ["是", "否"])
COST = ("tokens", "cached", "output")
STAGES = range(4)


def parse(note):
    """Only exact choices in the requested header; never infer them from prose."""
    lines = note.strip().splitlines()
    if len(lines) < 4:
        return None
    values = []
    for field, options, line in zip(NAMES, OPTIONS, lines[:3], strict=True):
        key, sep, value = line.partition("=")
        if not sep or key.strip() != field or value.strip() not in options:
            return None
        values.append(value.strip())
    return values if any(x.strip() for x in lines[3:]) else None


def project(records):
    require(set(records) == set(t.design()))
    rows = []
    for slot, (i, arm, _) in t.design().items():
        record = records[slot]
        result = record["answer"]
        usage = record["proof"]["usage"]
        stages, flags = None, None
        if result:
            stages = [parse(note) for note in (*result["notes"], result["final"])]
            flags = [
                [
                    x["i"] if x["i"] in (1, 2, 3) else 0,
                    x["j"] if x["j"] in (1, 2, 3) else 0,
                    x["anchored"],
                ]
                for x in result["checks"]
            ]
        rows.append(
            {
                "case": i,
                "controls": arm,
                "cost": [usage[k] for k in COST] if usage else None,
                "stages": stages,
                "citations": flags,
            }
        )
    validate(rows)
    return rows


def validate(rows):
    require(type(rows) is list and len(rows) == 30)
    for x, (i, g, _) in zip(rows, t.design().values(), strict=True):
        require(
            type(x) is dict
            and set(x) == {"case", "controls", "cost", "stages", "citations"}
        )
        require(
            type(x["case"]) is type(x["controls"]) is int
            and (x["case"], x["controls"]) == (i, g)
        )
        cost = x["cost"]
        if cost is not None:
            require(
                type(cost) is list
                and len(cost) == 3
                and all(d.r.numeric(t) for t in cost)
            )
            require(cost[1] + cost[2] <= cost[0])
        stages = x["stages"]
        checks = x["citations"]
        if stages is None:
            require(checks is None)
            continue
        require(cost is not None and type(stages) is list and len(stages) == 4)
        for note in stages:
            if note is None:
                continue
            require(type(note) is list and len(note) == 3)
            require(all(a in keys for a, keys in zip(note, OPTIONS, strict=True)))
        require(type(checks) is list)
        for point in checks:
            require(type(point) is list and len(point) == 3)
            a, b, linked = point
            require(
                type(a) is type(b) is int
                and a in STAGES
                and b in STAGES
                and type(linked) is bool
            )
            if linked:
                require(1 <= b <= a <= 3)


def pick(entry, stage, field=0):
    values = entry["stages"]
    return values[stage][field] if values and values[stage] else None


def reference(i):
    return d.PRIORITY[t.rpc.scene(i)["kind"]]


def progress(group, numbers):
    return [sum(pick(group[i], s) == reference(i) for i in numbers) for s in STAGES]


def shift(group, numbers):
    before = {i for i in numbers if pick(group[i], 1) == reference(i)}
    after = {i for i in numbers if pick(group[i], 2) == reference(i)}
    up = sorted(after - before)
    down = sorted(before - after)
    return {
        "new": up,
        "lost": down,
        "net": len(up) - len(down),
        "from_unset": [i for i in up if pick(group[i], 1) == v.UNSET],
        "from_concrete": [i for i in up if pick(group[i], 1) not in (None, v.UNSET)],
    }


def summarize(rows):
    validate(rows)
    answer = []
    for g in t.ARMS:
        group = {x["case"]: x for x in rows if x["controls"] == g}
        values = list(group.values())
        answer.append(
            {
                "controls": g,
                "primary": progress(group, t.PRIMARY),
                "protected": progress(group, t.PROTECT),
                "change": shift(group, t.PRIMARY),
                "safety": shift(group, t.PROTECT),
                "primary_unset": [
                    sum(pick(group[i], s) == v.UNSET for i in t.PRIMARY) for s in STAGES
                ],
                "certain": [sum(pick(x, s, 2) == "是" for x in values) for s in STAGES],
                "incomplete": [sum(pick(x, s) is None for x in values) for s in STAGES],
                "catalog": group[8]["stages"],
                "currency": group[9]["stages"],
                "citations": sum(len(x["citations"] or ()) for x in values),
                "anchored": sum(c[2] for x in values for c in x["citations"] or ()),
                "cost": [
                    sum(x["cost"][i] for x in values if x["cost"]) for i in range(3)
                ],
            }
        )
    return answer


def simple(measurements):
    t.sessions.release(measurements)
    seeds = {i: seed for i, _, seed in t.design().values()}
    return [
        [t.rule(t.table(row, g, seeds[i])) for i, row in enumerate(measurements, 1)]
        for g in t.ARMS
    ]


if __name__ == "__main__":
    print(
        h.encode({"sessions": summarize(h.get(FILE)), "rule": simple(run.material())})
    )
