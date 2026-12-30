"""R307. Follow frozen E alerts through the original investigation before opening any grades."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from scripts import harness_session as h
from scripts import pilot_notice_freeze as seal
from scripts import pilot_tool_receipts as receipt
from scripts import preflight_cohorts as cohorts
from scripts import preflight_priority as priority
from triage import (
    decision_log_time,
    dispatch_arguments,
    drift_log_followup,
    holmes_io,
    log_arguments,
    table_columns,
    tool_coach,
)
from triage.redecision import require

DOC = seal.pilots.ROOT / "docs" / "PRIORITY_RECOVERY.json"
DIGEST = "323b20a58e2f07af88a731d66c9e928b15815be3ab75b5afe3bba8fae826cba6"
TIME = ("start_time", "end_time")
METHOD = {
    "missing_parameter": "quote",
    "bad_time": "time",
    "column": "columns",
    "selector": "selector",
}


@dataclass(frozen=True, repr=False)
class Request:
    number: int
    turn: int
    visible: int
    name: str
    args: dict | None
    outcome: str
    state: str
    time_supported: bool


def params(req, link):
    fn = req["function"]
    if link == "ambiguous":
        return None
    if link != "unparsed":
        return holmes_io.parse_object(fn["arguments"])
    problem = dispatch_arguments.diagnose(fn)
    if not problem and fn["name"] == receipt.LOG:
        problem = log_arguments.lookback_filter(
            fn["arguments"]
        ) or log_arguments.lookback_pair(fn["arguments"])
    return problem.params if problem and problem.quoted else None


def requests(history, rows):
    calls = tool_coach._arrivals(history, latest_only=False)
    out = {}
    for (pos, req, reply), r in zip(calls, rows, strict=True):
        i = r["issued"]
        require(
            pos["issued"] == i
            and pos["turn"] == r["turn"]
            and pos["visible_from"] > r["turn"]
        )
        name = req["function"]["name"]
        if name not in (receipt.LOG, receipt.JQ, receipt.TABLE):
            continue
        args = params(req, r["link"])
        outcome = r["outcome"]
        state = "none"
        if args is None:
            state = "unknown"
        elif outcome == "returned":
            if name == receipt.LOG:
                state = (
                    "data" if drift_log_followup._page(args, req, reply) else "unknown"
                )
            else:
                state = "data"
        elif outcome in ("empty", "no_data"):
            state = "empty"
        supported = (
            name == receipt.LOG
            and args is not None
            and decision_log_time._supported(req)
        )
        out[i] = Request(
            i, r["turn"], pos["visible_from"], name, args, outcome, state, supported
        )
    return out


def later(source, candidate):
    if (
        not source.args
        or not candidate.args
        or source.name != candidate.name
        or candidate.turn < source.visible
    ):
        return False
    if not source.args.get("namespace") or source.args[
        "namespace"
    ] != candidate.args.get("namespace"):
        return False
    if source.name == receipt.LOG:
        return bool(
            source.args.get("pod_name")
            and source.args["pod_name"] == candidate.args.get("pod_name")
        )
    return bool(
        source.args.get("kind")
        and source.args["kind"].lower() == candidate.args.get("kind", "").lower()
    )


def narrow(source, candidate):
    if not later(source, candidate) or candidate.outcome == "missing_parameter":
        return False
    before = source.args
    after = candidate.args
    if source.outcome == "missing_parameter":
        return holmes_io._same_json(before, after)
    if source.outcome == "column":
        plan = table_columns._columns(before)
        return bool(plan and plan[2] and holmes_io._same_json(plan[2], after))
    if source.outcome == "selector":
        return bool(
            before.get("field_selector") == "null"
            and after.get("field_selector") in (None, "")
            and holmes_io._same_json(
                {k: v for k, v in before.items() if k != "field_selector"},
                {k: v for k, v in after.items() if k != "field_selector"},
            )
        )
    require(source.outcome == "bad_time")
    fields = {k for k in TIME if before.get(k) == "null"}
    diff = {
        k
        for k in before.keys() | after.keys()
        if k not in before
        or k not in after
        or not holmes_io._same_json(before[k], after[k])
    }
    if not fields or fields != diff or not fields <= after.keys():
        return False
    return all(after[k] != "null" for k in fields) and candidate.time_supported


def track(source, reads):
    matches = [r for r in reads.values() if later(source, r)]
    return {
        "issued": source.number,
        "turn": source.turn,
        "visible": source.visible,
        "method": METHOD[source.outcome],
        "reconstructed": source.args is not None,
        "peers": [
            {
                "issued": r.number,
                "turn": r.turn,
                "state": r.state,
                "narrow": narrow(source, r),
            }
            for r in matches
        ],
    }


def coverage(alerts, *, specific, immediate=False):
    """Maximum cardinality matching. A single response is never evidence for two repairs."""
    if not alerts:
        return "no_alert"
    options = {
        a["issued"]: [
            p["issued"]
            for p in a["peers"]
            if p["state"] == "data"
            and (not specific or p["narrow"])
            and (not immediate or p["turn"] == a["visible"])
        ]
        for a in alerts
    }
    require(len(options) == len(alerts))
    assigned = {}

    def match(source, seen):
        for item in options[source]:
            if item in seen:
                continue
            seen.add(item)
            if item not in assigned or match(assigned[item], seen):
                assigned[item] = source
                return True
        return False

    count = sum(match(n, set()) for n in options)
    return "all" if count == len(alerts) else "some" if count else "none"


def audit(history, rows, picks, expected):
    calls = requests(history, rows)
    alerts = [track(calls[i], calls) for i in picks]
    found = cohorts.batch.assess(rows, picks)
    require(found["first"] == expected and found["tally"].get("not_rejected", 0) == 0)
    return {
        "exact": expected == "exact",
        "alerts": alerts,
        "broad": coverage(alerts, specific=False),
        "narrow": coverage(alerts, specific=True),
        "next": coverage(alerts, specific=True, immediate=True),
    }


def recover():
    frozen = priority.verified()
    targets = cohorts.verified()
    result = {"reference": cohorts.DIGEST}
    for group, items in priority.inputs():
        receipts = {}
        samples = {}
        for case, raw in items:
            history = seal.messages(raw)
            rows = receipt.audit(history, raw["tool_calls"])
            receipts[case] = rows
            samples[case] = audit(
                history,
                rows,
                frozen[group][case]["explicit"],
                targets[group]["cases"][case]["first"]["explicit"],
            )
        require(h.digest(receipts) == targets[group]["digest"])
        result[group] = samples
    return result


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST and result["reference"] == cohorts.DIGEST)
    return result


if __name__ == "__main__":
    require(h.digest(recover()) == DIGEST)
    for name in ("pilot", "learn"):
        print(
            name,
            Counter(
                (r["broad"], r["narrow"])
                for r in verified()[name].values()
                if r["exact"]
            ),
        )
