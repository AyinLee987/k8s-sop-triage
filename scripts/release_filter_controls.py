"""Counterfactual row visibility after escaping a fixed ReplicaSet revision path."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import release_handoff as trial
from scripts import table_column_controls as tables
from triage import holmes_io, query_review
from triage.redecision import require


def _filters(changed):
    both = ("cart-blue", "cart-green")
    one = both[:1]
    return (
        (None, both, both),
        ("^cart-blue", one, one),
        ("<none>", both, ()),
        ("17$", (), () if changed else one),
    )


def run(source, jq, path):
    raw = holmes_io.parse_json(path.read_text(encoding="utf8"))
    require(isinstance(raw, list) and len(raw) == 9)
    trial._sealed()
    template = trial.queries._templates(source)["table"]
    total = Counter()
    with tables.table._sandbox(jq, query_tools=True) as folder:
        for version in range(3):
            for pattern, original, corrected in _filters(version == 1):
                pair = ((trial._UNESCAPED, 2, original), (trial._REV, 1, corrected))
                for columns, index, expected in pair:
                    item = {
                        **trial._SCOPE,
                        "columns": columns,
                        "stdout": raw[3 * version + index],
                        "stderr": "",
                    }
                    page = tables._fixture_reply(folder, template, item, pattern)
                    params = tables._params(item, pattern)
                    require(
                        query_review._classify("table", params, page) == ("nonempty" if expected else "empty")
                    )
                    require(tuple(row.split()[0] for row in page["rows"]) == expected)
                    total["receipts"] += 1
                total["pairs"] += 1
                total["filtered"] += int(pattern is not None)
                total["different"] += int(original != corrected)
                total["lost"] += int(bool(set(original) - set(corrected)))
                total["gained"] += int(bool(set(corrected) - set(original)))
    return total


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "jq", "capture"):
        cli.add_argument("--" + name, type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(run(args.source, args.jq, args.capture), sort_keys=True))
