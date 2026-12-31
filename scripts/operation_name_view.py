"""R407. Show the exact changes in the anonymized trace table, after sealing."""

from pathlib import Path

from scripts import operation_name_result as result

DOC = result.DOC.with_name("OPERATION_NAME.html")
TEMPLATE = Path(__file__).with_suffix(".html")


def _trace(group, rows):
    kind, arms = result.t.grouping(rows)
    result.need(kind == group["group"] and arms.keys() == group["ranks"].keys())
    table = [[src, name, None, None] for src, name, *_ in rows]
    for arm, names in arms.items():
        masked, ranks = result.t.mask(rows, names)
        result.need(ranks == group["ranks"][arm])
        for i in ranks:
            table[i - 1][2:] = [arm, masked[i - 1][1]]
    return table


def _cohort(row):
    return {
        "ids": row["ids"],
        "pairs": {
            p: {k: v[k] for k in ("gain", "loss", "new_wrong_send")}
            for p, v in row["pairs"].items()
            if p in ("OX", "CX")
        },
        "stable_fix": row["stable_fix"],
        "stable_reverse": row["stable_reverse"],
        "opportunity": row["opportunity"],
        "reverse_opportunity": row["reverse_opportunity"],
    }


def project(report, replies, prior, plan, labels, traces):
    score, tickets = report["score"], {}
    for k, group in sorted(plan["groups"].items()):
        choices = {a: prior[k][a] for a in "BD"}
        choices.update(replies[k])
        tickets[k] = {
            "target": labels[k]["service"],
            "group": group["group"],
            "delta": group["chars_delta"],
            "answers": {
                a: {f: r[f] for f in ("service", "dispatch")} if r else None
                for a, r in choices.items()
            },
            "trace": _trace(group, traces[k]["trace"]),
        }
    return {
        "tickets": tickets,
        "all": _cohort(score["all"]),
        "main": _cohort(score["main"]),
        "unmatched": score["unmatched_C"],
        "missing": {a: score["missing"][a] for a in "OXC"},
        "complete": report["complete"],
        "passed": score["passed"],
    }


def render():
    data = project(
        result.verified(),
        result.run.verified()[0],
        result.previous.verified()[0],
        result.t.verified(),
        result.first.verified()["labels"],
        result.t.old.traces.verified(),
    )
    template = TEMPLATE.read_text(encoding="utf8")
    result.need(template.count("__DATA__") == 1)
    return template.replace("__DATA__", result.h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
