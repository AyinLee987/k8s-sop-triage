"""A visible table may not tell whether selector.app was checked. Only public fixtures."""

import json
import sys
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_table_literals import table
from test_tool_localization_query import _raw

from scripts import drift_table_sources
from triage import decision_drift, tool_coach, turn_replay

_NAMES = ("shippingservice", "paymentservice")
_PATH = Path(__file__).resolve().parents[1] / "experiments/tableprinter/service-pairs.json"
_DATA = json.loads(_PATH.read_text(encoding="utf8"))


def _call(snapshot, name, kind):
    page = snapshot["pages"][name][kind]
    lines = page["stdout"].splitlines()
    error = page["stderr"].strip() or None
    result = table(
        *lines[1:],
        field="metadata.name=" + name,
        kind="services",
        error=error,
        header=None if error else lines[0],
    )
    result["result"]["params"]["columns"] = _DATA["columns"][kind]
    return result


def _read(snapshot, name, kind):
    out = snapshot["pages"][name][kind]["stdout"].splitlines()
    assert len(out) == 2
    assert out[0].split() == ["NAME", "PORT", "TYPE", "APP"]
    obj, port, typ, app = out[1].split()
    assert obj == name and port == "50051" and typ == "ClusterIP"
    return app


def cases():
    for snapshot in _DATA["cases"]:
        truth = tuple(snapshot["selectors"]) == _NAMES
        for order, projections in product((_NAMES, _NAMES[::-1]), product(("label", "selector"), repeat=2)):
            original = [_call(snapshot, n, "original") for n in order]
            retry = [_call(snapshot, n, p) for n, p in zip(order, projections, strict=True)]
            history = _raw(original, retry)["messages"]
            missing = [i for i, p in enumerate(projections) if p == "label"]
            different = any(
                _read(snapshot, n, p) != n for n, p in zip(order, projections, strict=True) if p == "selector"
            )
            if different or not missing:
                status = "stop"
                assert truth == (not different)
            elif len(missing) == 1:
                status = "one"
                name = order[missing[0]]
                assert truth == (_read(snapshot, name, "selector") == name)
            else:
                status = "two"
            yield history, status, missing, truth


def audit():
    counts = Counter()
    groups = defaultdict(set)
    hidden = defaultdict(set)
    for h, status, missing, truth in cases():
        report = decision_drift.locate(h, compacted=False)
        assert report and [r["issued"] for r in decision_drift.first_verified(report)] == [1, 2]
        counts.update([status])
        counts.update(
            expected=len(missing),
            losses=len(report.get("column_losses", ())),
            gaps=len(report["gaps"]),
            located=len(drift_table_sources.changes(h, report)),
        )
        if status == "one":
            [target] = missing
            counts.update(first=target == 0, last=target == 1)
            # Only application output and status are held fixed. Echoes contain the query.
            actual = []
            for _, q, r in tool_coach._arrivals(h, latest_only=False):
                fn = q["function"]
                state, body = turn_replay.visible_body(json.loads(fn["arguments"]), r, fn["name"])
                assert state == "verified"
                actual.append(body)
            suffix = tuple(actual)
            groups[suffix].add(target)
            hidden[json.dumps(h, sort_keys=True)].add(truth)
    counts.update(blind_groups=len(groups), indistinguishable=len(hidden))
    assert all(v == {0, 1} for v in groups.values())
    assert all(v == {False, True} for v in hidden.values())
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(audit()))
