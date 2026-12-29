"""Offline audit of Event object names and Pod subjects. Never replace a request."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

from scripts import harness_session as h
from scripts import incident_run as incident
from triage import incident_query as query

FILE = Path(__file__).resolve().parents[1] / "docs" / "EVENT_SUBJECT_AUDIT.json"
MODELS = {"gpt-6.2-sol": "sol", "gpt-6.3-astra": "astra"}
GUARD_MS = 11
LIMIT = 32


def require(ok):
    if not ok:
        raise ValueError("inconsistent Event audit")


def ms(seconds):
    value = Decimal(str(seconds)) * 1000
    require(value.is_finite() and int(value) == value and value >= 0)
    return int(value)


def prior_pod(name, issued, earlier):
    for row in earlier:
        parts = row["op"].split()
        pod = (len(parts) in (2, 3) and parts[0] == "logs") or (
            len(parts) == 2 and parts[0] == "pods"
        )
        if row["n"] < issued and row.get("digest") and pod and parts[1] == name:
            yield row


def completed(row, at_ms):
    return (
        row.get("at") is not None
        and row.get("duration") is not None
        and ms(row["at"]) + ms(row["duration"]) + GUARD_MS < at_ms
    )


def hint(op, issued, at_ms, earlier):
    words = op.split()
    if len(words) != 2 or words[0] != "events":
        return "not_named"
    seen = list(prior_pod(words[1], issued, earlier))
    if any(completed(row, at_ms) for row in seen):
        return "seen_pod"
    return "overlap" if seen else "none"


def identity(event, pod):
    """Check the subject, not the Event object's own name. Missing IDs stay unknown."""
    ref = event.get("involvedObject") or {}
    meta = pod.get("metadata") or {}
    ns = meta.get("namespace")
    if not (
        ns
        and meta.get("name")
        and ref.get("kind") == "Pod"
        and ref.get("namespace") == ns == (event.get("metadata") or {}).get("namespace")
        and ref.get("name") == meta["name"]
    ):
        return "unrelated"
    uid = ref.get("uid")
    if not all(isinstance(v, str) and v.strip() for v in (uid, meta.get("uid"))):
        return "unknown"
    return "same" if uid == meta["uid"] else "other"


def summary_of_prefix(rows):
    require(
        1 <= len(rows) <= LIMIT
        and [r["n"] for r in rows] == list(range(1, len(rows) + 1))
    )
    named = []
    for i, r in enumerate(rows, 1):
        at = ms(r["at"])
        earlier = rows[: i - 1]
        tag = hint(r["op"], i, at, earlier)
        if tag != "not_named":
            name = r["op"].split()[1]
            matches = [v for v in prior_pod(name, i, earlier) if completed(v, at)]
            tables = [
                v
                for v in earlier
                if v["op"] == "events" and v.get("digest") and completed(v, at)
            ]
            named.append(
                {
                    "issued": i,
                    "ms": at,
                    "hint": tag,
                    "prior": [
                        [
                            v["n"],
                            v["op"].split()[0],
                            v["lines"],
                            ms(v["at"]) + ms(v["duration"]),
                        ]
                        for v in matches
                    ],
                    "tables": [
                        [v["n"], v["lines"], ms(v["at"]) + ms(v["duration"])]
                        for v in tables
                    ],
                    "after": LIMIT - i,
                    "recorded": "digest" in r,
                }
            )
        # Only validate outcome fields after calculating the decision.
        values = {"lines", "bytes", "digest"} & set(r)
        require(
            not values
            or (
                len(values) == 3
                and re.fullmatch("[a-f0-9]{64}", r["digest"])
                and all(type(r[k]) is int and r[k] >= 0 for k in ("lines", "bytes"))
            )
        )
        ms(r["duration"])
    return {
        "calls": len(rows),
        "tables": sum(r["op"] == "events" for r in rows),
        "named": named,
    }


def history(lab):
    ledger = {}
    seen = set()
    for entry in h.get(lab / "roster.json"):
        case = entry["case"]
        require(
            re.fullmatch(r"F[TLV][0-9]{2}", case)
            and case not in ledger
            and set(entry["seats"]) == set(MODELS)
        )
        ledger[case] = {}
        for model, key in entry["seats"].items():
            require(re.fullmatch("[a-zA-Z0-9_-]+", key) and key not in seen)
            seen.add(key)
            folder = lab / "seats" / key
            rows = [h.get(f) for f in sorted(folder.glob("[0-9][0-9].json"))]
            ledger[case][MODELS[model]] = summary_of_prefix(rows)
    require(len(ledger) == 34)
    return ledger


FROZEN = {
    "136": "5b941eddb46cc4fecf8235e180d6e2c63b2cda02cc9ed56da7a4f5af16e49156",
    "140": "c871bd0d42cbe154a9e6fdc7b459f0b9ce29be55bc0f25ef2bbf34794cdb4608",
}


def unique(events):
    result = {}
    for event in events:
        meta = event["metadata"]
        uid = meta.get("uid")
        require(isinstance(uid, str) and uid and event["kind"] == "Event")
        require(result.setdefault(uid, event) == event)
    return list(result.values())


def replay(source):
    incident.validate(source)
    ok, table = query.query(source, {"command": "events"})
    require(ok)
    events = unique([json.loads(v) for v in table.splitlines()])
    pods = source["resources"]["pods"]
    by_pod = []
    for pod in pods:
        name = pod["metadata"]["name"]
        ok, text = query.query(source, {"command": "events " + name})
        if ok:
            exact = json.loads(text)
            require(exact["metadata"]["name"] == name and exact in events)
        else:
            require(not any(x["metadata"]["name"] == name for x in events))
        subjects = Counter(identity(x, pod) for x in events)
        by_pod.append(
            {
                "exact": identity(exact, pod) if ok else "none",
                **{k: subjects[k] for k in ("same", "other", "unknown")},
            }
        )
    refs = [e.get("involvedObject", {}) for e in events]
    return {
        "events": len(events),
        "pod_refs": sum(r.get("kind") == "Pod" for r in refs),
        "no_version": sum(not r.get("apiVersion") for r in refs),
        "pods": by_pod,
    }


def audit(lab, root):
    snapshots = {}
    for key, digest in FROZEN.items():
        source = h.get(root / f"cases{key}" / "01" / "source.json")
        require(h.digest(source["resources"]) == digest)
        snapshots[key] = replay(source)
    return {"v4": history(lab), "snapshots": snapshots}


def summarize(data):
    history = data["v4"]
    require(
        set(history)
        == {
            f"F{letter}{i:02}"
            for letter, n in (("L", 10), ("V", 8), ("T", 16))
            for i in range(1, n + 1)
        }
    )
    by_model = {name: Counter() for name in MODELS.values()}
    for rows in history.values():
        require(set(rows) == set(by_model))
        for model, entry in rows.items():
            calls = entry["calls"]
            require(
                1 <= calls <= LIMIT
                and 0 <= entry["tables"] <= calls - len(entry["named"])
            )
            stats = by_model[model]
            stats.update(calls=calls, tables=entry["tables"], named=len(entry["named"]))
            seen = set()
            for record in entry["named"]:
                n = record["issued"]
                require(
                    0 < n <= calls and n not in seen and record["after"] == LIMIT - n
                )
                seen.add(n)
                tag = record["hint"]
                require(
                    tag in ("seen_pod", "overlap", "none")
                    and bool(record["prior"]) == (tag == "seen_pod")
                )
                require(len(record["tables"]) <= entry["tables"])
                for i, kind, lines, end in record["prior"]:
                    require(
                        i < n
                        and kind in ("logs", "pods")
                        and lines >= 0
                        and end + GUARD_MS < record["ms"]
                    )
                for i, lines, end in record["tables"]:
                    require(i < n and lines >= 0 and end + GUARD_MS < record["ms"])
                stats[tag] += 1
                stats["completed"] += record["recorded"]
                stats["at_limit"] += record["after"] == 0
    sources = {}
    require(set(data["snapshots"]) == set(FROZEN))
    for key, snap in data["snapshots"].items():
        require(
            0 <= snap["pod_refs"] <= snap["events"]
            and 0 <= snap["no_version"] <= snap["events"]
        )
        total = Counter(pods=len(snap["pods"]))
        for item in snap["pods"]:
            require(item["exact"] in ("none", "same", "other", "unknown", "unrelated"))
            total["exact"] += item["exact"] != "none"
            total["exact_same"] += item["exact"] == "same"
            total["with_subject"] += bool(
                item["same"] + item["other"] + item["unknown"]
            )
            total["with_current"] += bool(item["same"])
            for k in ("same", "other", "unknown"):
                require(type(item[k]) is int and item[k] >= 0)
                total[k] += item[k]
        total["no_active_match"] = snap["pod_refs"] - sum(
            total[k] for k in ("same", "other", "unknown")
        )
        require(total["no_active_match"] >= 0)
        sources[key] = total
    return {"models": by_model, "snapshots": sources}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private", nargs=2, type=Path, metavar=("V4", "ARCHIVE"))
    args = parser.parse_args()
    data = audit(*args.private) if args.private else h.get(FILE)
    print(h.encode(summarize(data)))


if __name__ == "__main__":
    main()
