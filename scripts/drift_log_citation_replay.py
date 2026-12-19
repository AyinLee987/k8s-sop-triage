"""Check numeric evidence locations against the retained log experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from scripts import drift_log_limit_replay as replay
from scripts import log_budget_review as experiment
from triage import decision_log_citations as audit
from triage.redecision import require

# Digests of hand-transcribed public first replies to the synthetic task.
_DIGESTS = {
    "U": "ccba9751e71a53e2b7ae8958f9846e063a78bb23e41e3e3448e0c8d66bb48994",
    "V": "11cb36faf2bd0f411c362b80edb3ccb8b859ef5f053496da154f567198dda246",
}
_DISPLAY = {"U1", "U2"}


def _local(folder):
    drafts = {}
    for batch, expected in _DIGESTS.items():
        with (folder / f"first{batch}945.json").open("rb") as stream:
            data = stream.read(65537)
        require(len(data) <= 65536 and hashlib.sha256(data).hexdigest() == expected)
        drafts.update(json.loads(data))
    require(set(drafts) == set(experiment.AUTHORS))
    return drafts


def _example(bounds, index):
    lines = ["| Pod | 完成 | 三位数 |", "|---|---:|---:|"]
    for key in replay.lab._CASES:
        a, b = [replay.lab._ORDER.index((key, kind)) + 1 for kind in (False, True)]
        lines.append(f"| frontend-{key} | {bounds[a][index]:,}（#{a}） | {bounds[b][index]:,}（#{b}） |")
    return "\n".join(lines)


def _verify(draft, cells, expected, bounds):
    require(sorted(c["issued"] for c in cells) == list(range(1, 11)))
    for cell in cells:
        n = cell["issued"]
        value = bounds[n][int(expected == "available")]
        require(cell["stage"] == expected and cell["column"] == 2 + int(replay.lab._ORDER[n - 1][1]))
        a, b = cell["number_span"]
        start, end = cell["citation_span"]
        require(draft[a:b] == f"{value:,}" and draft[start:end] == f"#{n}")
        require(draft.count("\n", 0, a) + 1 == cell["line"] == draft.count("\n", 0, start) + 1)


def run(api, folder=None):
    experiment.materials(api)
    history, bounds = replay._batch(api, False)
    if folder is None:
        drafts = {"U1": _example(bounds, 1), "U3": _example(bounds, 0)}
    else:
        drafts = _local(folder)
    original = audit._sources(history, 1)
    wrong = {i: original[n] for i, n in enumerate(replay.lab._ARRIVAL, 1)}
    counts = Counter()
    for author, draft in drafts.items():
        result = audit.review(history, draft)
        require(result == audit.review([history[0], *reversed(history[1:])], draft))
        require(result["state"] == "checked" and not result["unverified_rows"])
        _verify(draft, result["cells"], "available" if author in _DISPLAY else "matched", bounds)
        counts.update(c["stage"] for c in result["cells"])
        rows = audit._parse(draft)
        alternative = audit._compare(rows, wrong)
        counts["arrival_unverified_rows"] += len(alternative["unverified_rows"])
        counts["arrival_cells"] += len(alternative["cells"])
    return {"drafts": len(drafts), "same_after_reversal": True, **counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--drafts", type=Path, help="Only the two digest-checked local transcript files")
    args = parser.parse_args()
    print(json.dumps(run(replay.lab.source.pinned._load(args.source), args.drafts), sort_keys=True))
