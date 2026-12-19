"""Check current-batch views in the pinned Holmes loop. Only synthetic score controls."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as playback
from scripts import incident_stream_replay as stream
from scripts import redecision
from triage import decision_drift, drift_batch_review, holmes_io
from triage.redecision import require


class _Replay(playback._Replay):
    def __init__(self, history, archive):
        super().__init__(history, archive)
        self.reviews = []

    def _complete(self, *, messages, stream, **kwargs):
        if self.calls:
            key = f"batch-{self.calls}"
            job = self.observer.prepare_batch_review(messages, compacted=False, request_id=key)
            finish = None
            if job is not None:
                # Reconstruct the cut from the original live input, not the
                # observer's draft verdict or the complete reference.
                starts = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
                require(job["through_turn"] == self.calls == len(starts) and len(starts) > 1)
                expected = [
                    *messages[: starts[0]],
                    {"role": "user", "content": decision_drift._BATCH_BOUNDARY},
                    *messages[starts[-1] :],
                    drift_batch_review._question(),
                ]
                require(holmes_io._same_json(job["messages"], expected))
                finish = job["bind"](messages, compacted=False, sent=expected, request_id=key)
                require(callable(finish))
            self.reviews.append((key, finish))
        return super()._complete(messages=messages, stream=stream, **kwargs)


def _verify(history, reviews):
    # This phase runs only after both complete replays. There are no model responses.
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer" and report["turns"] == len(reviews) + 1)
    labels = playback.self_review_labels(history[:-1], report)
    verified = [a for a in decision_drift.verified_actions(report) if a["issued"] is not None]
    dependent = {a["turn"] for a in verified if a.get("prior")}
    totals = Counter()
    for t, (key, finish) in enumerate(reviews, 1):
        if t == 1 or t in dependent:
            require(finish is None)
            totals["initial" if t == 1 else "prior"] += 1
            continue
        issues = labels.get(t, [])
        body = json.dumps({"issues": issues})
        result = finish(body, request_id=key)
        require(
            result["through_turn"] == t
            and result["state"] == "checked"
            and result["input"] == "current_batch_only"
        )
        require("exact_first" not in result and not result["missed"] and not result["unverified"])
        require(result["paired_matches"] == [a["issued"] for a in verified if a["turn"] == t])
        require(finish(body, request_id=key) is None)
        totals.update(
            views=1,
            with_issue=int(bool(issues)),
            empty=int(not issues),
            pairs=len(issues),
            ties=int(len(issues) > 1),
            first=int(t == min(labels, default=None)),
        )
    return totals


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    counts = Counter()
    for _, history, archive in redecision.histories():
        before = stream._Replay(history, archive)
        after = _Replay(history, archive)
        sizes = before.drive(plain)
        require(after.drive(observed) == sizes)
        require(before.issued == after.issued and before.receipts == after.receipts)
        counts.update(sizes)
        counts.update(_verify(history, after.reviews))
    require((counts["runs"], counts["batches"], counts["tool_replies"]) == (24, 451, 898))
    require((counts["views"], counts["initial"], counts["prior"], counts["first"]) == (424, 24, 3, 18))
    require(counts["views"] == counts["empty"] + counts["with_issue"])
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - avoid emitting any source or observations
        raise SystemExit("Detached batch replay mismatch.") from None
