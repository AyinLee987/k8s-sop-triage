"""Count time-filtered empty pages visible before the next frozen Holmes choice.

No historical query is executed. The archive joins are checks on the replay,
never inputs to the temporary message builder. Emit aggregate counts only.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as replay
from scripts import redecision
from triage import decision_filters, drift_prompt, holmes_io, log_stages, trajectory
from triage.redecision import require


def _changed(expected, actual):
    """Map additions to replies by call ID, without retaining either string."""
    changes = {}
    size = 0
    current = set()
    for row in reversed(expected):
        if row["role"] != "tool":
            break
        current.add(row["tool_call_id"])
    for old, new in zip(expected, actual, strict=True):
        if holmes_io._same_json(old, new):
            continue
        require(old["role"] == "tool" and old["tool_call_id"] in current)
        key = old["tool_call_id"]
        require(key not in changes and "token_count" not in new)
        require(new["content"].startswith(old["content"]))
        suffix = new["content"][len(old["content"]) :]
        require(any(suffix.startswith("\n\n" + mark) for mark in drift_prompt._TEMPORARY_MARKS))
        require(
            holmes_io._same_json(
                {k: v for k, v in old.items() if k != "token_count"}, {**new, "content": old["content"]}
            )
        )
        changes[key] = [m for m in drift_prompt._TEMPORARY_MARKS if m in suffix]
        size += len(suffix.encode("utf8"))
    require(size <= 1024)
    return changes


def _empty(history, turn):
    """Only the last completed batch. No later choice or archival status."""
    sent, arrived = decision_filters._index(history)
    pages = {}
    for n, (visible, reply) in arrived.items():
        if visible != turn:
            continue
        pos, args = sent[n]
        require(pos + 1 == visible)
        page = decision_filters._empty(args, reply)
        if page:
            pages[reply["tool_call_id"]] = {"issued": n, "visible_from": turn, **page}
    return pages


class _Arm(replay._Replay):
    def __init__(self, history, archive):
        super().__init__(history, archive)
        self.empty = {}
        self.changed = {}

    def _complete(self, *, messages, stream, **kwargs):
        turn = self.calls + 1
        original = self.history[: len(messages)]
        changes = _changed(original, messages)
        if changes:
            self.changed[turn] = changes
        if turn > 1 and drift_prompt._log_batch(original):
            pages = _empty(original, turn)
            require(not pages.keys() & self.empty.keys())
            self.empty.update(pages)
        # The model and tool replies are fixed. Compare what would reach the
        # model, then let the existing replay validate the untouched transcript.
        return super()._complete(messages=original, stream=stream, **kwargs)


def _followups(history):
    """Replicate the first supported same-name batch, including attempts without valid replies."""
    sent, arrived = decision_filters._index(history)
    counts = Counter()
    for n, (_, args) in sent.items():
        if n not in arrived or decision_filters.log_filter_guard._classify_filters(args) != "contradiction":
            continue
        visible, reply = arrived[n]
        if not decision_filters._empty(args, reply):
            continue
        counts["contradictions"] += 1
        attempts = list(decision_filters._later(sent, arrived, args, visible))
        first = decision_filters._first(attempts, "turn")
        if len(first) != 1:
            counts["absent_or_tied"] += 1
            continue
        page = attempts[0].get("page", {})
        if page.get("state") == "rows":
            counts["first_rows"] += 1
        elif page.get("state") == "empty" and page["stage"] == "time":
            counts["first_time_empty"] += 1
        else:
            counts["other_or_unknown"] += 1
    return counts


def _stats(raw, arm):
    events = trajectory.review(raw)
    archive = raw["tool_calls"]
    observed = log_stages.inspect(raw, events) or {"rows": []}
    pages = {archive[p["call"] - 1]["tool_call_id"]: p for p in observed["rows"]}
    counts = Counter(
        logs=sum(e["tool"] == "fetch_pod_logs" for e in events["events"]),
        no_data=sum(e["tool"] == "fetch_pod_logs" and e["status"] == "no_data" for e in events["events"]),
        archive=len(pages),
        prefix=len(arm.empty),
        both=len(pages.keys() & arm.empty.keys()),
        edited_batches=len(arm.changed),
        edited_replies=sum(map(len, arm.changed.values())),
    )
    counts.update(_followups(arm.history))
    times = set()
    for key, page in arm.empty.items():
        if key in pages:
            require(all(pages[key][k] == v for k, v in page.items() if k != "issued"))
        counts["empty_" + page["stage"]] += 1
        if page["stage"] != "time":
            continue
        require(page["outside"] > 0 and page["window"])
        t = page["visible_from"]
        times.add(t)
        counts["result_" + page["hint"]] += 1
        edits = arm.changed.get(t, {})
        counts["same_reply"] += int(key in edits)
        counts["other_reply_only"] += int(bool(edits) and key not in edits)
        counts["unchanged_batch"] += int(not edits)
    counts["time_batches"] = len(times)
    counts["time_runs"] = int(bool(times))
    return counts


def run(source):
    loop = replay.stream.loop
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    plain = loop._compile(source, False)
    full = loop._compile(
        source,
        True,
        shadow=True,
        verified_prompt=True,
        endpoint_followup=True,
        log_followup=True,
        metadata_followup=True,
        symptom_scope=True,
        repair_guidance=True,
        cart_counts=True,
        log_count_guide=True,
        log_display_guide=True,
    )
    totals = Counter()
    sizes = Counter()
    for _, raw in redecision._records():
        h = holmes_io.evidence_history(raw)
        a = raw["tool_calls"]
        control = replay.stream._Replay(h, a)
        arm = _Arm(h, a)
        base = control.drive(plain)
        require(arm.drive(full) == base and control.issued == arm.issued and control.receipts == arm.receipts)
        require(arm.observer and arm.observer.observed == arm.calls)
        sizes.update(base)
        totals.update(_stats(raw, arm))
    require(sizes["runs"] == 24 and sizes["batches"] == 451 and sizes["tool_replies"] == 898)
    return {"same_per_arm": sizes, "pages": totals}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    try:
        print(json.dumps(run(parser.parse_args().source), sort_keys=True))
    except Exception:  # noqa: BLE001 - keep private transcripts out of failure output
        parser.exit(2, "Cannot verify the fixed empty-page replay.\n")
