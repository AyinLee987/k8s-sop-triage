"""Use the real, pinned log filters on one line. Never infer a draft error from an empty page."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

_FILTERS = (
    ("excluded", "timeout|retry", "TIME|RETRY", 1, 1),
    ("absent", "denied|retry", "DENY|DENIED|RETRY", 0, 0),
    ("partial", "timeout|retry", "retry", 1, 0),
    ("none", "timeout|retry", None, 1, 0),
)


def _windows():
    for flags in product((False, True), repeat=3):
        yield {
            k: None for k, present in zip(("start_time", "end_time", "limit"), flags, strict=True) if present
        }
    for end, limit in product((False, True), repeat=2):
        yield {"start_time": "-120", **({"end_time": None} if end else {}), **({"limit": 1} if limit else {})}
    for limit in ({}, {"limit": 1}):
        yield {"start_time": "2025-01-01T00:58:00Z", "end_time": "2025-01-01T01:00:00Z", **limit}


def run(source):
    from drift_log_defaults_controls import _SOURCE, _assistant
    from log_time_counterfactual import _session

    from scripts import log_window_repro
    from triage import decision_drift, holmes_io
    from triage.redecision import require

    invoke = _session(source)
    counts = Counter()
    for window in _windows():
        for label, include, exclude, matched, removed in _FILTERS:
            sent = {**_SOURCE, **window, "filter": include}
            if exclude is not None:
                sent["exclude_filter"] = exclude
            draft = _assistant("trial-0", sent)
            before = json.dumps(draft)
            step = decision_drift.pending([draft], compacted=False)
            require(step and before == json.dumps(draft))
            expected = label in ("absent", "excluded")
            if step["events"]:
                require(expected)
                require(
                    step["events"] == [{"issued": 1, "turn": 1, "kind": "empty_by_construction", "prior": []}]
                )
                counts["located"] += 1
            request, call, reads = invoke(json.dumps(sent), "2025-01-01T00:59:59Z Timeout\n")
            require(sorted(reads) == [False, True] and request.id == "trial-0")
            saved = call.to_client_dict()["result"]
            require(
                holmes_io._same_json(
                    saved["params"],
                    {**dict.fromkeys(("start_time", "end_time", "limit", "exclude_filter")), **sent},
                )
            )
            require(saved["status"] == ("no_data" if expected else "success"))
            visible = call.to_llm_message()["content"]
            require("Total logs found before filtering: 1\n" in visible)
            require(f"Matched: {matched} logs" in visible)
            if exclude:
                require(f"Excluded: {removed} logs" in visible)
            require(("Timeout\n" in visible) == (not expected))
            counts[label] += 1
    require(counts["located"] == 28 and all(counts[k] == 14 for k, *_ in _FILTERS))
    return {"holmes": log_window_repro.SHA, **counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
