"""Critique checkable checkout claims without access to a scenario or model answer key.

Only for the known serial path in checkout_self_review. Report order is
observable, but does not establish the causal order of mistakes.
"""

from __future__ import annotations

import json
from collections import Counter

from triage.holmes_io import parse_object
from triage.redecision import require

from . import checkout_changes as changes
from . import checkout_components as lab
from . import checkout_self_review as form
from . import checkout_witness as witness


def _missing(view, path):
    # Identify proposed missing calls by one-based full-path slot, including zeros.
    witness.replay(view, path)
    return [[i + 1, form.TAGS[k], s, e] for i, (k, s, e) in enumerate(path.calls) if i not in path.positions]


def _proposal(ref, now, paths):
    return [_missing(view, path) for view, path in zip((ref, now), paths, strict=True)]


def restore(view, rows):
    """Check a handoff by restoring the full order using only the visible calls and the supplement."""
    names = lab.methods(view.lines)
    require(type(rows) is list and len(rows) + len(view.calls) == len(names))
    missing = {}
    for row in rows:
        require(type(row) is list and len(row) == 4)
        pos, tag, left, right = row
        require(type(pos) is int and 1 <= pos <= len(names) and pos - 1 not in missing)
        require(tag == form.TAGS[names[pos - 1]])
        missing[pos - 1] = (names[pos - 1], left, right)
    positions = tuple(i for i in range(len(names)) if i not in missing)
    spans = dict(zip(positions, view.calls, strict=True)) | missing
    result = witness.Completion(tuple(spans[i] for i in range(len(names))), positions)
    witness.replay(view, result)
    return result


def _bounds(ref, now, k, side):
    x, y = (k, None) if side == "upper" else (None, k)
    paths = witness.extreme(ref, y, x), witness.extreme(now, x, y)
    return witness.growth(ref, now, paths)[k], paths


def _budgets(view):
    # Each member is a whole, mutually exclusive layout. No mixing between layouts.
    return sorted(
        [
            [[d, "".join(sorted(form.TAGS[k] for k in owners))] for d, owners in layout]
            for layout in changes.envelope(view, True).layouts
        ]
    )


def leader_issue(ref, now, claim):
    form._codes(claim, {"-", "?"})
    candidates = witness.alternatives(ref, now)
    if len(candidates) == 2:
        if claim == "?":
            return None
        return {"reason": "different_leaders", "possible": [_proposal(ref, now, p) for p in candidates]}
    top = lab._leaders(witness.growth(ref, now, candidates[0]))
    if set(claim) == ({form.TAGS[k] for k in top} or {"-"}):
        return None
    if claim == "?":
        # One example alone cannot justify uniqueness. Expose every allowed budget.
        return {"reason": "recheck_all_layouts", "budgets": [_budgets(ref), _budgets(now)]}
    return {"reason": "contradicted", "possible": [_proposal(ref, now, candidates[0])]}


def review(ref, now, draft):
    """Return all contradicted fields, with a pointer to the first in A/B/C report order."""
    form.validate(draft)
    require(ref.lines == now.lines)
    before, after = ref.durations(), now.durations()
    issues = {}
    for k, v in zip(form.NAMES[:-1], draft["A"], strict=True):
        if v != sum(after[k]) - sum(before[k]):
            issues.setdefault("A", {})[form.TAGS[k]] = {
                "visible": [[i + 1 for i, c in enumerate(view.calls) if c[0] == k] for view in (ref, now)]
            }
    for k, pair in zip(form.NAMES, draft["B"], strict=True):
        for side, stated in zip(("lower", "upper"), pair, strict=True):
            value, paths = _bounds(ref, now, k, side)
            if value == stated:
                continue
            # A feasible point outside the claim refutes an overly narrow interval.
            # To reject an unattainable endpoint, show all constraints instead.
            if (side == "lower" and value < stated) or (side == "upper" and value > stated):
                proof = {"reason": "outside_claim", "possible": _proposal(ref, now, paths)}
            else:
                proof = {"reason": "unattainable", "budgets": [_budgets(ref), _budgets(now)]}
            issues.setdefault("B", {}).setdefault(form.TAGS[k], {})[side] = proof
    if problem := leader_issue(ref, now, draft["C"]):
        issues["C"] = {"-": problem}
    first = next(iter(issues), "-")
    return {"first": first, "which": "".join(issues[first]) if issues else "-", "issues": issues}


def audit():
    # Only the evaluator may look up frozen responses and their expected labels.
    record = parse_object(form.SAMPLE.read_bytes())
    form.summarize(record)
    out = Counter()
    for row in record["runs"]:
        i, _ = form.assignment()[row["id"]]
        for stage, entry in zip(("draft", "final"), row["answers"], strict=True):
            draft = {k: entry[k] for k in "ABC"}
            proof = review(*form.pair(i), draft)
            require({k: set(items) for k, items in proof["issues"].items()} == form.errors(i, draft))
            out[stage + "_checked"] += 1
            out[stage + "_flagged"] += int(proof["first"] != "-")
    compared = Counter()
    seen = set()
    for ref, now, _ in witness.samples():
        if (ref, now) in seen:
            continue
        seen.add((ref, now))
        old = changes.compare(ref, now)["nondecreasing"]
        text = "?" if old is None else "".join(form.TAGS[k] for k in old) or "-"
        issue = leader_issue(ref, now, text)
        if issue and "possible" in issue:
            variants = []
            for proposal in issue["possible"]:
                paths = [restore(v, r) for v, r in zip((ref, now), proposal, strict=True)]
                variants.append(lab._leaders(witness.growth(ref, now, paths)))
            require(len(variants) == 2 and variants[0] != variants[1])
        compared[issue["reason"] if issue else "keep"] += 1
    return {"model_archive": dict(out), "distinct_rule_claims": dict(compared)}


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
