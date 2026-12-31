"""R354. Audit frozen service sets without learning a threshold from the labels."""

from collections import defaultdict

METHODS = ("threshold", "all_containers", "min", "drop", "empty")


def _services(values):
    if not isinstance(values, list) or any(
        not isinstance(v, str) or not v.strip() for v in values
    ):
        raise ValueError("invalid service list")
    return frozenset(values)


def _score(keys, predictions, truth):
    exact, unknown, multiple = [], [], []
    items = {"hit": [], "miss": [], "extra": []}
    for k in sorted(keys):
        choice = predictions[k]
        if choice is None:
            unknown.append(k)
            continue
        if len(choice) > 1:
            multiple.append(k)
        if choice == truth[k]:
            exact.append(k)
        for field, names in (
            ("hit", choice & truth[k]),
            ("miss", truth[k] - choice),
            ("extra", choice - truth[k]),
        ):
            items[field].extend([k, s] for s in sorted(names))
    result = {
        "n": len(keys),
        "exact": len(exact),
        "exact_cases": exact,
        "unknown": len(unknown),
        "unknown_cases": unknown,
        "multiple_cases": multiple,
    }
    for field, pairs in items.items():
        result[field] = len(pairs)
        result[field + "_items"] = pairs
    return result


def _group(keys, predictions, truth):
    def report(ids):
        return {
            "n": len(ids),
            "methods": {
                m: _score(ids, values, truth) for m, values in predictions.items()
            },
        }

    positive = {k for k in keys if truth[k]}
    return {**report(keys), "cpu": report(positive), "no_cpu": report(keys - positive)}


def _templates(cases, predictions, truth):
    groups = defaultdict(list)
    for k in sorted(cases):
        groups[cases[k]["signature"]].append(k)
    conflicts, labels, split = {}, {}, defaultdict(list)
    choices = {m: {} for m in METHODS}
    for signature, keys in groups.items():
        if len({truth[k] for k in keys}) != 1:
            conflicts[signature] = keys
            continue
        labels[signature] = truth[keys[0]]
        for m in METHODS:
            values = {predictions[m][k] for k in keys}
            if len(values) > 1:
                split[m].append(signature)
            choices[m][signature] = next(iter(values)) if len(values) == 1 else None
    return {
        "n": len(groups),
        "members": dict(groups),
        "conflicts": conflicts,
        "ambiguous": dict(split),
        "scored": _group(set(labels), choices, labels),
    }


def evaluate(cases, truth):
    """Unknown predictions cannot earn exact credit, even on a negative case."""
    if cases.keys() != truth.keys():
        raise ValueError("different case sets")
    labels = {k: _services(v) for k, v in truth.items()}
    predictions = {m: {} for m in METHODS}
    splits = {"discovery": set(), "validation": set()}
    for k, row in cases.items():
        if (
            row["split"] not in splits
            or not row["signature"]
            or row["choices"].keys() != set(METHODS)
        ):
            raise ValueError("invalid case metadata")
        splits[row["split"]].add(k)
        for name, values in row["choices"].items():
            predictions[name][k] = None if values is None else _services(values)
    known = {cases[k]["signature"] for k in splits["discovery"]}
    validation = splits["validation"]
    reused = {k for k in validation if cases[k]["signature"] in known}
    groups = {name: _group(keys, predictions, labels) for name, keys in splits.items()}
    check = groups["validation"]
    gate = {
        "seven": len(validation) == 7,
        "both": check["cpu"]["n"] > 0 and check["no_cpu"]["n"] > 0,
        "exact": check["methods"]["threshold"]["exact"] == len(validation),
    }
    return {
        **groups,
        "all": _group(set(cases), predictions, labels),
        "templates": _templates(cases, predictions, labels),
        "reused": sorted(reused),
        "novel": sorted(validation - reused),
        "gate": gate,
        "passed": all(gate.values()),
    }
