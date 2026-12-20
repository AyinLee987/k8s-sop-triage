"""Check which earlier batches a rule needs, keeping every later choice fixed.

This is not a rollout. No original tool or model call is executed.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift, redecision, review_queue
from triage import decision_drift, drift_prompt, holmes_io
from triage.redecision import digest, require


def _positions(history, through, keep):
    starts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    require(0 < through < len(starts) and through in keep and keep <= set(range(1, through + 1)))
    selected = history[: starts[0]]
    for turn in sorted(keep):
        batch = history[starts[turn - 1] : starts[turn]]
        require(all(m["role"] == "tool" for m in batch[1:]))
        selected.extend(batch)
    turn, numbers = drift_prompt._checked_history(selected)
    require(turn == len(keep))
    ids = {n: key for key, n in numbers.items()}
    times = dict(enumerate(sorted(keep), 1))
    return {
        ids[a["issued"]]: _signature(a, ids, times) for a in decision_drift._completed_actions(selected, turn)
    }


def _signature(item, ids, times=None):
    facts = {k: v for k, v in item.items() if k not in ("turn", "verified_from", "issued", "prior")}
    if times is not None and "prior_visible_from" in facts:
        # It became available after the retained source batch. The next
        # retained decision need not be the next original decision.
        facts["prior_visible_from"] = times[facts["prior_visible_from"] - 1] + 1
    facts["delay"] = item["verified_from"] - item["turn"]
    facts["prior_ids"] = [ids[n] for n in item.get("prior", ())]
    return facts


def sensitivity(history, actions):
    reqs, _ = holmes_io.completed_tools(history)
    ids = dict(enumerate(reqs, 1))
    turns = {
        req["id"]: turn
        for turn, m in enumerate((m for m in history if m["role"] == "assistant"), 1)
        for req in m.get("tool_calls") or ()
    }
    counts = Counter()
    for turn in sorted({a["turn"] for a in actions}):
        batch = [a for a in actions if a["turn"] == turn]
        expected = {ids[a["issued"]]: _signature(a, ids) for a in batch}
        require(len(expected) == len(batch))
        full = set(range(1, turn + 1))
        require(holmes_io._same_json(expected, _positions(history, turn, full)))
        single = _positions(history, turn, {turn}) if turn > 1 else expected
        for key, facts in expected.items():
            if turn == 1:
                counts["first_turn"] += 1
                continue
            same = holmes_io._same_json(single.get(key), facts)
            counts["same_in_isolation" if same else "changed_in_isolation"] += 1
            refs = {turns[other] for other in facts["prior_ids"]}
            if not refs:
                continue
            require(max(refs) < turn)
            counts["uses_prior"] += 1
            counts["reference_" + facts["kind"]] += 1
            retained = _positions(history, turn, refs | {turn})
            without = _positions(history, turn, full - refs)
            counts["restored_by_prior_batches"] += int(holmes_io._same_json(retained.get(key), facts))
            counts["absent_without_prior_batches"] += int(key not in without)
            for label, variant in (("isolated", single), ("with", retained), ("without", without)):
                if key not in variant:
                    state = "absent"
                elif holmes_io._same_json(variant[key], facts):
                    state = "same"
                elif variant[key]["verified_by"] == "reply" and facts["verified_by"] == "draft":
                    state = "wait_for_reply"
                elif variant[key]["kind"] == facts["kind"]:

                    def local(subset):
                        return {
                            k: v for k, v in subset.items() if k not in ("prior_ids", "prior_visible_from")
                        }

                    state = "reference_only" if local(variant[key]) == local(facts) else "changed_basis"
                else:
                    state = "other_kind"
                counts[f"{label}_{state}"] += 1
            counts["cites_other_flagged_action"] += int(
                bool(set(facts["prior_ids"]).intersection(ids[x["issued"]] for x in actions))
            )
            require(holmes_io._same_json(expected, _positions(history, turn, full)))
    return counts


def visible(entry, first):
    # This reproduces the first-position plus checklist policy of e0bda21e.
    old = review_queue.first_visible(entry)
    shown = {(h["turn"], h["issued"], h["call"]) for h in entry["hints"]} if old else set()
    if incident_drift._addition(first, entry, old):
        shown.update((r["turn"], r["issued"], r["archive"]) for r in first)
    return shown


def compare(raw):
    original = digest(raw)
    entry = review_queue.local_entry(raw)
    first = incident_drift.first_tools(raw, entry)
    require(first is not None)
    shown = visible(entry, first)
    history = holmes_io.evidence_history(raw)
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer")
    actions = [a for a in decision_drift.verified_actions(report) if a["issued"] is not None]
    rows = incident_drift._bind(history, raw["tool_calls"], actions)
    extra = {(h["turn"], h["call"]) for k in ("column_checks", "filter_checks") for h in entry.get(k, ())}
    missing = [r for r in rows if (r["turn"], r["issued"], r["archive"]) not in shown]
    require(not any(r in missing for r in first))
    counts = Counter(
        investigations=1,
        tools=len(rows),
        shown=len(rows) - len(missing),
        missing=len(missing),
        affected=int(bool(missing)),
        missing_beyond_other_checks=sum((r["turn"], r["archive"]) not in extra for r in missing),
        later=sum(r["turn"] > rows[0]["turn"] for r in rows),
        different_turns=int(len({r["turn"] for r in rows}) > 1),
    )
    counts.update(sensitivity(history, actions))
    require(digest(raw) == original)
    return counts, Counter(r["kind"] for r in missing)


def collect():
    counts, kinds = Counter(), Counter()
    for _, raw in redecision._records():
        row, missing = compare(raw)
        counts.update(row)
        kinds.update(missing)
    require(counts["investigations"] == 24 and counts["tools"] == 40 and counts["different_turns"] == 11)
    return {"counts": dict(counts), "missing_types": dict(kinds)}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True, indent=2))
