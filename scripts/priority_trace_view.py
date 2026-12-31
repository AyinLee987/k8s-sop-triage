"""Build the offline field-level viewer. Only enumerations and request positions enter the page."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from scripts import harness_session as h
from scripts import priority_visibility as view
from scripts import relay_checkpoint, relay_result, upstream_result
from triage import boutique
from triage.redecision import require

TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = view.DOC.with_name("PRIORITY_TRACE.html")
DELIMITER = "<!--TRACE_DATA-->"
TOOLS = {
    "fetch_skill": "skill",
    "TodoWrite": "notes",
    "boutique_pod_metrics": "metrics",
    "kubernetes_count": "count",
    "kubernetes_tabular_query": "table",
    "kubernetes_jq_query": "jq",
    "fetch_pod_logs": "log",
}
CATEGORIES = {
    "returned",
    "empty",
    "no_data",
    "permission",
    "missing_pod",
    "repeat",
    "unresolved_resource",
    "bad_time",
    "missing_parameter",
    "selector",
    "column",
    "jq_syntax",
    "jq_runtime",
}


def targets():
    out = {}
    grading = view.prev.grades.grading
    for group in ("pilot", "learn"):
        rows, key = grading.load(
            grading.REPO / "results" / "grading" / ("v4-" + group) / "grades_final.json"
        )
        for k, row in rows.items():
            question = grading.question(k)
            name = f"{question}-r{key[k]['repeat']}"
            groups = view.prev.answer(question, row)
            out[name] = [
                n
                for label in ("location", "mechanism", "correct")
                for n in sorted(groups[label])
            ]
    return out


def project(raw, known, k, labels, selection, reference, story):
    history = view.follow.seal.messages(raw)
    rows = view.follow.receipt.audit(history, raw["tool_calls"])
    visible = view.collect(raw, selection, rows)
    require(visible["last"] == known["last"] and visible["turn"] == known["trigger"])
    require(re.fullmatch(r"F[LV][0-9]{2}-r[123]", k))
    batches = [[] for _ in range(known["last"])]
    u = view.follow.tool_coach._arrivals(history, latest_only=False)
    for (position, req, _), row in zip(u, rows, strict=True):
        i, t = row["issued"], row["turn"]
        require(position == {"issued": i, "turn": t, "visible_from": t + 1})
        tool = TOOLS[req["function"]["name"]]
        name = view.prev.target(req)
        require(name is None or name in boutique.SERVICES)
        outcome = row["outcome"]
        require(outcome in CATEGORIES)
        if tool == "log" and name and outcome == "returned":
            (state,) = [x["state"] for x in visible["logs"][name] if x["issued"] == i]
            require(state in ("unknown", "data"))
            outcome = state
        batches[t - 1].append([i, tool, name, outcome])
    require(not batches[-1] and all(batches[:-1]))
    alerts = selection["explicit"]
    selected = [a["issued"] for a in story["alerts"]]
    require(alerts == selected)
    first = view.follow.cohorts.batch.ref.first(
        rows, lambda r: r["outcome"] in view.follow.receipt.REJECT
    )
    require(
        view.follow.cohorts.batch.assess(rows, alerts)["first"]
        == reference["first"]["explicit"]
    )
    peers = {
        str(a["issued"]): [
            [p["issued"], p["narrow"]] for p in a["peers"] if p["state"] == "data"
        ]
        for a in story["alerts"]
    }
    causes = []
    for name, t in zip(labels, known["targets"], strict=True):
        require(
            name in boutique.SERVICES
            and view.exposure(visible, name)
            == {a: b for a, b in t.items() if a != "issue"}
        )
        causes.append(
            {
                "name": name,
                "issue": t["issue"],
                "metric": t["metric"],
                "data": t["data"],
            }
        )
    return {
        "case": k,
        "passed": known["passed"],
        "exact": known["exact"],
        "empty": known["actions"]["repeated"] != "skip",
        "alert": alerts,
        "old": selection["original"],
        "first": first["ids"] if first else [],
        "trigger": known["trigger"],
        "reference": first["turn"] if first else None,
        "peers": peers,
        "causes": causes,
        "batches": batches,
    }, rows


def frames():
    legacy = view.prev.verified()
    visible = view.verified()["cases"]
    outcome = view.follow.verified()
    selection = view.prev.preflight_priority.verified()
    anchor = view.follow.cohorts.verified()
    labels = targets()
    results = {}
    for group, items in view.prev.preflight_priority.inputs():
        linked = {}
        for name, raw in items:
            require(
                name not in results
                and visible[name]["passed"]
                == (legacy["cases"][name]["issue"] == "pass")
            )
            results[name], linked[name] = project(
                raw,
                visible[name],
                name,
                labels[name],
                selection[group][name],
                anchor[group]["cases"][name],
                outcome[group][name],
            )
        require(h.digest(linked) == anchor[group]["digest"])
    require(len(results) == 42 and results.keys() == labels.keys() == visible.keys())
    add_mentions(results)
    add_registration(results)
    return [results[k] for k in sorted(results)]


def add_registration(results):
    stage = relay_checkpoint.verified()
    plan = relay_checkpoint.s.verified()
    replies = handoff_replies(stage, plan)
    require(stage["initial"].keys() == results.keys())
    for j, (k, _) in plan["first"].items():
        p = plan["pages"][k]
        mark = stage["first"]["part"]["records"][j]["marks"]
        case = results[k]
        require({o["name"] for o in case["causes"]} == set(stage["truth"][k]))
        positions = {
            n: t for t, batch in enumerate(case["batches"], 1) for n, *_ in batch
        }
        require(all(positions[n] <= p["cut"] for n in p["early"]["usable"]))
        case["registration"] = {
            "cut": p["cut"],
            "available": len(p["early"]["usable"]),
            "short": p["early"]["abridged"],
            "refs": mark["refs"] if mark is not None else None,
            "targets": stage["truth"][k],
            "sham": stage["sham"][k],
            "final": replies[k],
        }


def handoff_replies(stage, plan):
    block = relay_result.verified()["last"]
    selected = relay_result.unpack(block, stage, plan)
    out = {k: {} for k in selected}
    for j, (k, arm) in plan["last"].items():
        mark = block["part"]["records"][j]["marks"]
        refs = mark["refs"] if mark is not None else None
        require(selected[k][arm] == (list(refs) if refs is not None else None))
        out[k][arm] = refs
    return out


def add_mentions(results):
    audit = upstream_result.verified()
    marks = upstream_result.scan.verified()
    require(results.keys() == marks.keys())
    for k, row in results.items():
        record = marks[k]
        require(record["last"] == len(row["batches"]))
        row["speech"] = record["spoken"]
        row["notes"] = record["todos"]
        row["mentions"] = {
            ch: record["channels"][ch] for ch in ("body", "alias", "todo")
        }
        row["upstream"] = []
    for detail in audit["details"]:
        service = detail["service"]
        require(service in boutique.SERVICES)
        for key in (detail["name"], *detail["peers"]):
            peer = key != detail["name"]
            require(results[key]["passed"] == peer)
            results[key]["upstream"].append(
                {
                    "service": service,
                    "peer": peer,
                    "logs": marks[key]["channels"]["log"].get(service, []),
                }
            )


def render(rows):
    template = TEMPLATE.read_text(encoding="utf8")
    require(rows and template.count(DELIMITER) == 1)
    return template.replace(DELIMITER, h.encode(rows).replace("<", r"\u003c"))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--create", action="store_true")
    args = cli.parse_args()
    text = render(frames())
    if args.create:
        with PAGE.open("x", encoding="utf8", newline="\n") as f:
            f.write(text)
    require(PAGE.read_text(encoding="utf8") == text)


if __name__ == "__main__":
    main()
