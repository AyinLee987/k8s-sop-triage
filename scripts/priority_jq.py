"""R306. Compete at most once with the R305 warning. Never run an archived expression."""

from __future__ import annotations

import re
from collections import Counter

from scripts import harness_session as h
from scripts import pilot_notice_freeze as seal
from scripts import preflight_cohorts as cohorts
from scripts import preflight_priority as priority
from triage import holmes_io, query_preflight
from triage.redecision import require

DOC = seal.pilots.ROOT / "docs" / "PRIORITY_JQ.json"
DIGEST = "2a338499e14235eb8c8ed9eac45e9f69fb388fb26e8f815f2a255c2c65296958"
ADDRESS = "address_index"
FALLBACK = "jq_fallback"
SCHEMES = {
    "base": (),
    "address": (ADDRESS,),
    "fallback": (FALLBACK,),
    "both": (ADDRESS, FALLBACK),
}


def drafts(history):
    """Select using only the current request. Preserve the whole assistant batch."""
    order = {}
    risks = {}
    turn = 0
    for msg in history:
        if msg["role"] != "assistant":
            continue
        turn += 1
        for req in msg.get("tool_calls") or ():
            i = len(order) + 1
            order[i] = turn
            if req["function"]["name"] != cohorts.obs.JQ:
                continue
            kind = query_preflight.risk(req, i, turn)
            if kind in (ADDRESS, FALLBACK):
                risks[i] = kind
    return order, risks


def merge(order, explicit, risks, enabled):
    require(len({order[i] for i in explicit}) <= 1)
    ids = set(explicit) | {i for i, k in risks.items() if k in enabled}
    if not ids:
        return []
    turn = min(order[i] for i in ids)
    return sorted(i for i in ids if order[i] == turn)


def confirm(risk, outcome, data):
    # Compare the specific diagnostic only after R303/R305 ID and body checks.
    first = (holmes_io.parse_object(data)["stderr"] or "").partition("\n")[0]
    if risk == ADDRESS and outcome == "jq_runtime":
        return bool(
            re.fullmatch(
                r'jq expression failed\. jq: error \(at <stdin>:\d+\): Cannot index string with string "ip"',
                first,
            )
        )
    if risk == FALLBACK and outcome == "jq_syntax":
        return first.startswith(
            "jq expression failed. jq: error: syntax error, unexpected //,"
        )
    return False


def selected(rows, marked):
    earliest = cohorts.batch.ref.first(
        rows, lambda r: r["outcome"] in cohorts.obs.REJECT
    )
    first = set(earliest["ids"] if earliest else ())
    decisions = {}
    for key, ids in marked.items():
        report = cohorts.batch.assess(rows, ids)
        decisions[key] = {
            "ids": ids,
            "label": report["first"],
            "unrejected": report["tally"].get("not_rejected", 0),
            "covers": bool(first and first <= set(ids)),
        }
    return decisions


def summarize(cases):
    result = {}
    for key in SCHEMES:
        pairs = [(x["decisions"]["base"], x["decisions"][key]) for x in cases.values()]
        result[key] = {
            "totals": dict(sorted(Counter(r["label"] for _, r in pairs).items())),
            "gains": sum(
                a["label"] != "exact" and r["label"] == "exact" for a, r in pairs
            ),
            "losses": sum(
                a["label"] == "exact" and r["label"] != "exact" for a, r in pairs
            ),
            "unrejected": sum(r["unrejected"] for _, r in pairs),
            "only_unrejected": sum(
                bool(r["ids"]) and len(r["ids"]) == r["unrejected"] for _, r in pairs
            ),
        }
    return result


def sensitivity(cases):
    relevant = [r for r in cases.values() if r["first_ids"]]
    clean = [r for r in relevant if not r["first_missing"]]
    return {
        "raw": len(relevant),
        "no_missing": len(clean),
        "original_covers": sum(r["original_covers"] for r in relevant),
        "new_coverage": sum(
            not r["original_covers"] and r["decisions"]["base"]["covers"]
            for r in relevant
        ),
        "no_missing_exact": {
            key: sum(r[key] for r in clean)
            for key in ("original_exact", "log_exact", "base_exact")
        },
    }


def audit(raw, frozen):
    history = seal.messages(raw)
    order, risks = drafts(history)
    marked = {k: merge(order, frozen["explicit"], risks, v) for k, v in SCHEMES.items()}
    rows = cohorts.obs.audit(history, raw["tool_calls"])
    require(order == {r["issued"]: r["turn"] for r in rows})
    req, _ = holmes_io.completed_tools(history)
    archive = {x["tool_call_id"]: x for x in raw["tool_calls"]}
    by_issue = {
        i: archive[ident]["result"]["data"]
        for i, ident in enumerate(req, 1)
        if i in risks
    }
    checks = []
    for i, kind in risks.items():
        outcome = rows[i - 1]["outcome"]
        checks.append(
            {
                "issued": i,
                "risk": kind,
                "outcome": outcome,
                "confirmed": confirm(kind, outcome, by_issue[i]),
            }
        )
    first = cohorts.batch.ref.first(rows, lambda r: r["outcome"] in cohorts.obs.REJECT)
    ids = first["ids"] if first else []
    decisions = selected(rows, marked)
    return rows, {
        "checks": checks,
        "decisions": decisions,
        "first_ids": ids,
        "first_missing": any(
            rows[i - 1]["outcome"] == "missing_parameter" for i in ids
        ),
        "original_covers": bool(ids and set(ids) <= set(frozen["original"])),
        "original_exact": bool(ids and ids == frozen["original"]),
        "log_exact": bool(ids and ids == frozen["log_once"]),
        "base_exact": decisions["base"]["label"] == "exact",
    }


def recover():
    origin = cohorts.verified()
    frozen = priority.verified()
    output = {"cohorts": cohorts.DIGEST}
    for group, items in priority.inputs():
        linked = {}
        cases = {}
        for case, raw in items:
            linked[case], cases[case] = audit(raw, frozen[group][case])
            require(
                cases[case]["decisions"]["base"]["label"]
                == origin[group]["cases"][case]["first"]["explicit"]
            )
        require(h.digest(linked) == origin[group]["digest"])
        observed = Counter(
            x["risk"] + "_" + ("confirmed" if x["confirmed"] else x["outcome"])
            for m in cases.values()
            for x in m["checks"]
        )
        output[group] = {
            "risks": dict(sorted(observed.items())),
            "summary": summarize(cases),
            "sensitivity": sensitivity(cases),
            "cases": cases,
        }
    return output


def verified():
    report = h.get(DOC)
    require(h.digest(report) == DIGEST and report["cohorts"] == cohorts.DIGEST)
    return report


if __name__ == "__main__":
    require(h.digest(recover()) == DIGEST)
    for g in ("pilot", "learn"):
        print(g, verified()[g]["summary"])
