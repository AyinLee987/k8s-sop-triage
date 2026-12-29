"""R240. Replay prefix-visible quota evidence as a review hold, without assigning request blame."""

from __future__ import annotations

import argparse

from scripts import history_quota as quota
from scripts import symptom_holmes_regrade as grade

h, need, edits, prior = grade.h, grade.need, grade.symptom, grade.prior
ROOT = prior.ROOT
LOCK = "18fd125064dd9c7b1aa0c59b4a5a3ffced1d6695f23e82d8e5068ce3c3463ab2"
DOC = ROOT / "SYMPTOM_HOLDS.json"
DIGEST = "9a9ef329fd3c8f3ea23bbb485b9e15b49d9996bf597a454a31e4ebc3cfefc6f6"
ARMS = ("A1", "A2", "B1", "B2", "Q1", "Q2")
SIGNALS = ("off", "field", "metric", "named", "both")


def gates(record):
    metric = record["metric"]
    version = record["version"]
    hot = bool(metric and metric["hit"] > 0)
    lower = bool(
        version
        and version["container"] == "server"
        and version["new_m"] < version["old_m"]
    )
    return {
        "metric": hot,
        "named": lower,
        "both": hot and lower and record["name_link"],
    }


def when(record):
    """Field is only available at the handoff. Gates are tested against each prefix separately."""
    at = {"field": record["turns"] if record["field"] == "cpu" else None}
    for k, yes in gates(record).items():
        if not yes:
            at[k] = None
            continue
        fields = {
            "metric": ("metric",),
            "named": ("version",),
            "both": ("version", "metric"),
        }[k]
        at[k] = max(record[f]["at"][2] for f in fields)
    return at


def prefix(rs, metrics, turns, service):
    first = {}
    for i in range(1, turns + 1):
        versions = [entry for entry in rs if entry[0][2] <= i]
        observed = [entry for entry in metrics if entry[0][2] <= i]
        record = quota.evidence(versions, observed, service)
        for key, hit in gates(record).items():
            if hit:
                first.setdefault(key, i)
            else:
                need(key not in first)
    return first


def records():
    data = h.get(ROOT / "HOLMES_QUOTA.json")
    need(h.digest(data) == LOCK)
    return data


def recover():
    evidence = records()
    need(quota.collect() == evidence)
    papers = edits.hm.sources()
    visited = set()
    for batch, cases in edits.cross.old.BATCHES.items():
        for s, ix in edits.hm.eligible().items():
            if not ix or not s.startswith(cases):
                continue
            data = quota.io.read_response(
                edits.hm.old.archive_check.ROOT / batch / (s + ".json")
            )
            rs, readings, turns = quota.calls(data)
            for i in ix:
                key = f"{s}.{i}"
                seen = evidence[key]
                need(turns == seen["turns"])
                item = papers[s]["list"][i - 1]
                (service,) = quota.tr.object_services(item["object"])
                found = prefix(rs, readings[service], turns, service)
                need(
                    found
                    == {
                        k: v
                        for k, v in when(seen).items()
                        if k != "field" and v is not None
                    }
                )
                visited.add(key)
    need(visited == evidence.keys())
    return generate()


def hold(requested, signal, at):
    need(signal in SIGNALS)
    if requested is None:
        return None, []
    held = [i for i in requested if signal != "off" and at[i][signal] is not None]
    return [i for i in requested if i not in held], held


def versions():
    grade.check()
    _, _, marks = grade.original()
    new = h.get(grade.DOC)
    for k, (s, m, rep) in grade.design(grade.plans(), marks).items():
        marks[s, tuple(m), rep] = prior.judge(s[:4], new[k]["marks"])
    return marks


def analyze(group, plans, arm, signal, marks, at):
    selected = {}
    held = set()
    for s in sorted(group):
        move, blocked = hold(plans[s][arm], signal, at[s])
        selected[s] = {arm: move}
        held.update((s, i) for i in blocked)
    totals = edits.outcomes(selected, group, arm)
    ref = edits.cross.old.reference()
    waiting = {
        name: sorted(ref[k][0] for k in keys & held)
        for name, keys in edits.categories().items()
    }
    scores = []
    for rep in (1, 2):
        base = {s: marks[s, (), rep] for s in sorted(group)}
        current = {
            s: marks.get((s, tuple(v[arm] or []), rep)) for s, v in selected.items()
        }
        scores.append(
            {
                metric: prior.compare(base, current, metric)
                for metric in ("success", "strict")
            }
        )
    return {
        "original_left": totals,
        "hold": waiting,
        "reviews": len({s for s, _ in held}),
        "grades": scores,
    }


def generate():
    records_by_key = records()
    slots = edits.hm.eligible()
    at = {
        s: {i: when(records_by_key[f"{s}.{i}"]) for i in indices}
        for s, indices in slots.items()
    }
    ref = edits.cross.old.reference()
    public = {ref[s, i][0]: v for s, entries in at.items() for i, v in entries.items()}
    return {"turns": dict(sorted(public.items()))}


def summarize(data):
    need(data == generate())
    ref = edits.cross.old.reference()
    slots = edits.hm.eligible()
    at = {s: {i: data["turns"][ref[s, i][0]] for i in ix} for s, ix in slots.items()}
    plans, _ = edits.decisions(h.get(edits.DOC))
    marks = versions()
    return {
        p: {
            a: {
                signal: analyze(group, plans, a, signal, marks, at)
                for signal in SIGNALS
            }
            for a in ARMS
        }
        for p, group in edits.groups().items()
    }


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return summarize(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true")
    if parser.parse_args().audit:
        need(recover() == h.get(DOC))
    print(h.encode(check()))
