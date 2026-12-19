"""First tool notice from the raw messages only. Reconcile against the archive afterwards."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_error_scope, drift_single_notice, redecision
from triage import decision_drift, drift_first_notice
from triage.redecision import require


def replay(history):
    """Validate the exact activation boundary, with no archive, grades or next draft."""
    result = drift_first_notice.review(history, compacted=False)
    if result["state"] in ("quiet", "unverified"):
        return result["state"], None
    require(result["state"] in ("first", "prior"))
    t, phase = result["turn"], result["phase"]
    offsets = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    draft = offsets[t - 1] + 1
    require(history[draft - 1].get("tool_calls"))
    stop = draft if phase == "draft" else offsets[t] if len(offsets) > t else len(history)
    require(result["state"] == ("first" if stop == len(history) else "prior"))
    require(drift_first_notice.review(history[:stop], compacted=False) == {**result, "state": "first"})
    before = offsets[t - 1] if phase == "draft" else draft
    if phase == "reply" or t > 1:
        require(drift_first_notice.review(history[:before], compacted=False) == {"state": "quiet"})
    if phase == "reply":
        reverse = history[:draft] + history[draft:stop][::-1]
        require(drift_first_notice.review(reverse, compacted=False) == {**result, "state": "first"})
    ids = frozenset(item["issued"] for item in result["items"])
    require(ids)
    return "verified_prefix", drift_single_notice.Notice(t, ids, phase)


def check_boundaries(history):
    """Supply only the current prefix on each call. Never backfill a sibling after first notice."""
    counts = Counter()
    emitted = None
    for index, msg in enumerate(history):
        if msg["role"] == "assistant":
            phase = "draft" if msg.get("tool_calls") else "answer"
        elif msg["role"] == "tool" and (index + 1 == len(history) or history[index + 1]["role"] != "tool"):
            phase = "reply"
        else:
            continue
        result = drift_first_notice.review(history[: index + 1], compacted=False)
        state = result["state"]
        counts[phase] += 1
        counts[state] += 1
        if emitted is not None:
            require(result == {**emitted, "state": "prior"})
        elif state == "first":
            require(result["phase"] == phase)
            emitted = result
        else:
            require(state == "quiet")
    return counts


def run(*, all_prefixes=False):
    boundaries = Counter()
    cohort = Counter()
    score = Counter()
    comparison = Counter()
    for _, history, archive in redecision.histories():
        if all_prefixes:
            boundaries.update(check_boundaries(history))
        state, notice = replay(history)
        cohort[state] += 1
        # The proposed notice is frozen. Only the following comparison
        # receives the archive. Include unsupported histories in the denominator.
        report, scope = drift_error_scope._reconcile(history, archive)
        drafts = [
            a
            for a in decision_drift.actions(report)
            if a["issued"] is not None and decision_drift.locally_checkable(a)
        ]
        fields = scope.get("metadata_drafts", [])
        end = scope["decisions"]
        baselines = drift_single_notice.freeze(drafts, fields, scope["errors"], end)
        baseline = baselines["combined"]
        rows = drift_single_notice.score(
            {**baselines, "messages": notice}, decision_drift.verified_actions(report), fields, end
        )
        cohort.update(rows["cohort"])
        score.update(rows["messages"])
        comparison["same"] += int(baseline == notice)
        comparison["archive_only"] += int(bool(baseline and not notice))
        comparison["messages_only"] += int(bool(notice and not baseline))
        comparison["changed"] += int(bool(notice and baseline and notice != baseline))
        comparison["lost_exact"] += int(rows["combined"]["exact"] > rows["messages"]["exact"])
        comparison["gained_exact"] += int(rows["combined"]["exact"] < rows["messages"]["exact"])
    require((cohort["runs"], cohort["with_target"]) == (24, 18))
    result = {"cohort": cohort, "messages": score, "paired": comparison}
    if all_prefixes:
        require(boundaries["draft"] == boundaries["reply"] == 451)
        require(boundaries["answer"] == cohort["runs"])
        require(boundaries["first"] == score["sent"])
        result["boundaries"] = boundaries
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--all-prefixes", action="store_true", help="Also check every completed boundary")
    args = cli.parse_args()
    try:
        print(json.dumps(run(all_prefixes=args.all_prefixes), sort_keys=True))
    except Exception:  # noqa: BLE001 - suppress all private inputs
        raise SystemExit("Message-only first notice could not be verified.") from None
