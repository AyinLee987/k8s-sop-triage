"""Replay the first opportunity to question a first-container-only restart table.

Limited to the pinned learning archive. A name match on a later page does not
identify a historical Pod by UID. Never infer that an unseen counter was positive.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass

from scripts import redecision
from triage import (
    decision_columns,
    holmes_io,
    query_review,
    restart_claim,
    restart_coverage,
    tool_coach,
    tool_evidence,
    trajectory,
    turn_replay,
)
from triage.redecision import require

TABLE = "kubernetes_tabular_query"
JQ = "kubernetes_jq_query"
TOKEN = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
STATUS = ".status.containerStatuses[*]."
FIRST = ".status.containerStatuses[0].restartCount"


@dataclass(frozen=True)
class Fact:
    visible: int
    issued: int
    pod: str
    kind: str


def multiple(items, key):
    require(type(items) is list)
    names = [x[key] if key else x for x in items]
    require(all(isinstance(n, str) and TOKEN.fullmatch(n) for n in names))
    require(len(set(names)) == len(names))
    return len(items) > 1


def jq_fields(params, data):
    """Only interpret reviewed projection forms found in this frozen corpus."""
    expr = params["jq_expr"].replace(" ", "")
    rows = data["results"]
    if expr.startswith("[.items[]|"):
        require(len(rows) == 1)
        rows = rows[0]
    require(type(rows) is list)
    key = "pod" if "{pod:.metadata.name," in expr else "name"
    require("{" + key + ":.metadata.name," in expr)
    unique = set()
    for row in rows:
        name = row[key]
        require(TOKEN.fullmatch(name) and name not in unique)
        unique.add(name)
        if "containers:[.spec.containers[]|{name" in expr:
            if multiple(row["containers"], "name"):
                yield name, "spec"
        elif "containers:[.spec.containers[].name]" in expr and multiple(
            row["containers"], None
        ):
            yield name, "spec"
        for group in ("limits", "props", "mounts"):
            if group + ":[.spec.containers[]" in expr:
                field = "name" if group == "mounts" else "n"
                if multiple(row[group], field):
                    yield name, "spec"
        if "images:[.status.containerStatuses[]?|{name:.name," in expr and multiple(
            row["images"], "name"
        ):
            yield name, "status"
        if "restartCount" not in expr:
            continue
        if "restarts:[.status.containerStatuses[]?.restartCount]" in expr:
            counts = row["restarts"]
        else:
            groups = [
                g
                for g in ("statuses", "cstat", "cs")
                if g + ":[.status.containerStatuses[]|{" in expr
            ]
            require(len(groups) == 1)
            items = row[groups[0]]
            multiple(items, "name" if groups[0] == "statuses" else "n")
            k = "restarts" if "restarts:.restartCount" in expr else "restartCount"
            counts = [x[k] for x in items]
        require(
            isinstance(counts, list)
            and all(type(n) is int and 0 <= n < 2**31 for n in counts)
        )
        if len(counts) > 1:
            yield name, "multiple_counts"


def table_fields(params, data):
    table = restart_coverage.projection(params, data)
    paths = [col.partition(":")[2] for col in params["columns"].split(",")]
    if table is None:
        require(not any("restartCount" in path for path in paths))
        return
    if table["scope"] == "wildcard":
        for name, values in table["rows"].items():
            if len(values) > 1:
                yield name, "multiple_counts"
        return
    if not all(counter == (0,) for counter in table["rows"].values()):
        return
    for row in data["rows"]:
        fields = row.split()
        name = fields[paths.index(".metadata.name")]
        yield name, "first"
        for suffix in ("name", "ready"):
            if STATUS + suffix not in paths:
                continue
            values = fields[paths.index(STATUS + suffix)].split(",")
            if len(values) > 1:
                if suffix == "ready":
                    require(set(values) <= {"true", "false"})
                else:
                    require(multiple(values, None))
                yield name, "same_table"


def extract(history, archive):
    """Read arrivals in their visible order. No answer or grade is passed here."""
    known = {c["tool_call_id"]: c for c in archive}
    require(len(known) == len(archive))
    output = []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        tool = req["function"]["name"]
        if tool not in (JQ, TABLE):
            continue
        params = (
            decision_columns.table_args(req)
            if tool == TABLE
            else query_review._object(req["function"]["arguments"])
        )
        if not params:
            # The pinned invalid requests have no usable Pod count result.
            require(
                "restartcount" not in reply["content"].lower()
                and "restartcount" not in req["function"]["arguments"].lower()
            )
            continue
        if (
            params["kind"].lower() not in ("pod", "pods")
            or params["namespace"] != "boutique"
        ):
            continue
        state, body = turn_replay.visible_body(params, reply, tool)
        record = known[req["id"]]
        require(state == "verified" and record["tool_name"] == tool)
        require(
            not tool_evidence.problem(
                record, params, reply, body.strip(), compare_archive=True
            )
        )
        data = query_review._object(body)
        kind = "table" if tool == TABLE else "jq"
        category = query_review._classify(kind, params, data)
        if category != "nonempty":
            require(category in ("selector", "empty", "denied"))
            continue
        unpack = table_fields if tool == TABLE else jq_fields
        for pod, signal in unpack(params, data):
            output.append(Fact(pos["visible_from"], pos["issued"], pod, signal))
    return sorted(output, key=lambda f: (f.visible, f.issued))


def timeline(facts):
    """Consume a whole arrival batch before deduplicating each run's reminders."""
    groups = defaultdict(list)
    for fact in facts:
        groups[fact.visible].append(fact)
    sources = {}
    hints = {}
    covered = {}
    emitted = {}
    signals = {}
    for v, batch in sorted(groups.items()):
        for f in batch:
            if f.kind == "first":
                sources.setdefault(f.pod, f)
            elif f.kind == "multiple_counts":
                covered.setdefault(f.pod, v)
            elif f.kind in ("spec", "status", "same_table"):
                hints.setdefault(f.pod, f)
                if f.kind == "same_table":
                    hints[f.pod] = f
            else:
                raise ValueError("unknown fact")
        for pod in sorted(sources.keys() & hints.keys()):
            if pod in covered or pod in emitted:
                continue
            src, hint = sources[pod], hints[pod]
            emitted[pod] = v
            signals[pod] = (src, hint)
    return sources, covered, emitted, signals


def counters(facts, rounds, tools):
    sources, covered, emitted, signals = timeline(facts)
    alert = min(emitted.values(), default=None)
    broad = min((f.visible for f in sources.values()), default=None)
    unresolved = {pod: v for pod, v in emitted.items() if pod not in covered}
    left = min(unresolved.values(), default=None)

    def advance(v):
        return int(v is not None and any(v <= n < rounds for n in tools))

    first = [signals[p] for p in emitted if emitted[p] == alert]
    return {
        "submission": rounds,
        "blanket": broad,
        "blanket_early": advance(broad),
        "first_hint": alert,
        "lead": rounds - alert if alert is not None else None,
        "early": advance(alert),
        "still_early": advance(left),
        "table_issued": " ".join(map(str, sorted({a.issued for a, b in first}))),
        "hint_issued": " ".join(map(str, sorted({b.issued for a, b in first}))),
        "signal": " ".join(sorted({b.kind for a, b in first})),
        "direct": int(any(f.kind == "same_table" for f in facts)),
        "prior_or_same": int(
            any(
                p in covered and p not in emitted
                for p in sources
                if any(
                    f.pod == p and f.kind in ("spec", "status", "same_table")
                    for f in facts
                )
            )
        ),
        "later_multiple": int(any(p in covered for p in emitted)),
    }


def run():
    from tests.restart_report_replay import broad

    decisions = []
    for case, raw in redecision._records():
        messages = holmes_io.evidence_history(raw)
        holmes_io.completed_tools(messages)
        turns = [m for m in messages if m["role"] == "assistant"]
        require(holmes_io.replay_counts_match(raw, len(turns)))
        tools = [i for i, m in enumerate(turns, 1) if m.get("tool_calls")]
        require(turns[-1] == messages[-1] and not turns[-1].get("tool_calls"))
        observations = extract(messages[:-1], raw["tool_calls"])
        decisions.append((case, raw, counters(observations, len(turns), tools)))
    out = []
    for case, raw, counts in decisions:
        messages = holmes_io.evidence_history(raw)
        pending = {k: v for k, v in messages[-1].items() if k != "token_count"}
        old = restart_claim.review(messages[:-1], pending)
        state = trajectory.review(raw)["state"]
        if state not in ("review", "no_flags"):
            category = "unreadable"
        elif broad(trajectory.parse_report(raw)):
            category = "broad"
        else:
            category = "other"
        out.append({"run": case, "report": category, "old": int(bool(old)), **counts})
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", action="store_true")
    opts = parser.parse_args()
    data = run()
    if opts.csv:
        w = csv.DictWriter(sys.stdout, fieldnames=list(data[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(data)
    else:
        for group in ("broad", "other", "unreadable"):
            selected = [r for r in data if r["report"] == group]
            print(
                group,
                len(selected),
                Counter(
                    {
                        key: sum(r[key] for r in selected)
                        for key in (
                            "old",
                            "blanket_early",
                            "early",
                            "still_early",
                            "direct",
                            "prior_or_same",
                            "later_multiple",
                        )
                    }
                ),
            )


if __name__ == "__main__":
    main()
