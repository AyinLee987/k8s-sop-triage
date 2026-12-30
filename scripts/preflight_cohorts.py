"""R305. Explicit rejections in two archived cohorts, preserving unknown resource lookups."""

from __future__ import annotations

from collections import Counter

from scripts import harness_session as h
from scripts import pilot_batch_choices as batch
from scripts import pilot_notice_freeze as seal
from scripts import pilot_tool_receipts as obs
from scripts import preflight_priority as priority
from triage.redecision import require

DOC = seal.pilots.ROOT / "docs" / "PREFLIGHT_COHORTS.json"
DIGEST = "f4f4dab28f3d72ffb6ae0b5b12ec335f4099ad46aa8dadb0b942be25e4125f3b"
KEYS = (*batch.STRATEGIES, "explicit")


def evidence():
    old = batch.verified()
    for group, items in priority.inputs():
        archive = {}
        tools = {}
        for name, raw in items:
            history = seal.messages(raw)
            rows = obs.audit(history, raw["tool_calls"])
            require(all(r["outcome"] != "unresolved" for r in rows))
            archive[name] = rows
            tools[name] = [
                q["function"]["name"]
                for m in history
                if m["role"] == "assistant"
                for q in m.get("tool_calls") or ()
            ]
            require(len(tools[name]) == len(rows))
        if group == "pilot":
            require(h.digest(archive) == batch.ref.verified()["receipt_digest"])
            require(old["reference"] == batch.ref.DIGEST)
        yield group, archive, tools


def totals(rows):
    return {
        k: dict(sorted(Counter(r[k] for r in rows.values()).items()))
        for k in ("outcome", "link")
    }


def cohort(entries, tools, frozen):
    require(entries.keys() == frozen.keys() == tools.keys())
    sample = {}
    reports = {}
    flat = {}
    for case, rows in entries.items():
        flat.update({(case, r["issued"]): r for r in rows})
        results = {k: batch.assess(rows, frozen[case][k]) for k in KEYS}
        sample[case] = results
        reports[case] = {
            "events": [
                [
                    r["turn"],
                    r["issued"],
                    "log" if name == obs.LOG else "query",
                    r["outcome"],
                ]
                for r, name in zip(rows, tools[case], strict=True)
                if r["outcome"] not in ("returned", "no_data", "empty")
            ],
            "first": {k: results[k]["first"] for k in KEYS},
        }
    summary = {k: batch.summarize(sample, k) for k in KEYS}

    def count(tool):
        return sum(
            r["outcome"] in obs.REJECT
            and (tools[case][i - 1] == obs.LOG) == (tool == "log")
            for (case, i), r in flat.items()
        )

    return {
        "digest": h.digest(entries),
        "calls": len(flat),
        **totals(flat),
        "log_rejections": count("log"),
        "query_rejections": count("query"),
        "affected": sum(
            any(r["outcome"] in obs.REJECT for r in rows) for rows in entries.values()
        ),
        "equal_on": sum(
            v["log_all"]["ids"] == v["local_all"]["ids"] for v in sample.values()
        ),
        "summary": summary,
        "cases": reports,
    }


def recover():
    frozen = priority.verified()
    groups = {
        group: cohort(entries, tools, frozen[group])
        for group, entries, tools in evidence()
    }
    old = batch.verified()
    require(
        all(groups["pilot"]["summary"][k] == old["totals"][k] for k in batch.STRATEGIES)
    )
    return {"priorities": priority.DIGEST, **groups}


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST and result["priorities"] == priority.DIGEST)
    return result


if __name__ == "__main__":
    result = verified()
    require(h.digest(recover()) == DIGEST)
    for name in ("pilot", "learn"):
        print(
            name,
            result[name]["affected"],
            {k: r["first"] for k, r in result[name]["summary"].items()},
        )
