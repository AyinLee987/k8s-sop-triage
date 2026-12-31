"""R366. Build a standalone Chinese replay from the two sealed public views."""

from pathlib import Path

from scripts import pod_absence_result as result

DOC = result.DOC.with_name("POD_ABSENCE.html")
TAG = "<!--POD_ABSENCE-->"
h, need = result.h, result.need
EXAMPLES = [
    ["313-FV08", 22, "A"],
    ["313-FV08", 31, "R"],
    ["316-H01", 13, "K"],
    ["313-FL06", 24, "D"],
]


def frames():
    plan, summary = result.trial.verified(), result.verified()
    data = h.get(result.DOC)
    need(h.digest(data) == result.DIGEST and not summary["excluded"])
    need(plan.keys() == data["outcomes"].keys())
    sites = {}
    for key, scene in sorted(plan.items()):
        timeline, tables, events, seen = [], set(), set(), set()
        for log, label in zip(scene["logs"], data["outcomes"][key], strict=True):
            for proof in log["prior"].values():
                if "table" in proof:
                    tables.add(proof["table"])
                events.update(proof[f] for f in ("killed", "deleted") if f in proof)
            if label == "missing":
                label = "repeat" if log["pod"] in seen else "first"
                seen.add(log["pod"])
            timeline.append({**log, "result": label})
        need(not tables & events and not (tables | events) & {x["n"] for x in timeline})
        sites[key] = {
            "calls": scene["calls"],
            "logs": timeline,
            "tables": sorted(tables),
            "events": sorted(events),
        }
    for k, n, _ in EXAMPLES:
        need(any(x["n"] == n for x in sites[k]["logs"]))
    compare = {}
    for window, rules in summary["windows"].items():
        compare[window] = {}
        for rule, row in rules.items():
            for kind, requests in row["requests"].items():
                found = [
                    [k, log["n"]]
                    for k, site in sites.items()
                    for log in site["logs"]
                    if log["result"] == kind and rule in log["alerts"][window]
                ]
                need(found == requests)
            compare[window][rule] = {
                field: row[field]
                for field in (
                    "alerts",
                    "first",
                    "repeat",
                    "ok",
                    "other",
                    "precision",
                    "recall",
                )
            }
    return {
        "sites": sites,
        "examples": EXAMPLES,
        "compare": compare,
        "totals": summary["totals"],
        "changed": len(summary["after"]["changed_ok"]),
    }


def render():
    template = (
        Path(__file__).with_name("pod_absence_template.html").read_text(encoding="utf8")
    )
    need(template.count(TAG) == 1)
    return template.replace(TAG, h.encode(frames()).replace("<", r"\u003c"))


if __name__ == "__main__":
    need(DOC.read_text(encoding="utf8") == render())
