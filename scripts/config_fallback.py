"""R349. Cost of showing shared-name excerpts instead of fixed columns on selected pages."""

from scripts import column_visibility as visibility


def _fallback(doc, record, requests):
    pages = [p["issued"] for p in record["pages"]]
    if any(type(i) is not int for i in (*pages, *requests)):
        raise ValueError("expected integer request numbers")
    chosen = set(requests)
    if (
        len(chosen) != len(requests)
        or len(set(pages)) != len(pages)
        or not chosen <= set(pages)
    ):
        raise ValueError("unknown or repeated ReplicaSet request")
    b, d = visibility.VIEWS.index("B"), visibility.VIEWS.index("D")
    replacements = []
    for row, flags in zip(doc["rs"], record["rs"], strict=True):
        issued = row[0][0]
        if issued not in pages or len(flags) != len(visibility.VIEWS):
            raise ValueError("unaligned ReplicaSet row")
        values = list(flags)
        if issued in chosen:
            values[d] = values[b]
        replacements.append(values)
    return {**record, "rs": replacements}


def _items(layer, field):
    return {
        (key, name)
        for key, report in layer["details"].items()
        for name, service in report["services"].items()
        if service[field]["D"]
    }


def _cost(original, fallback):
    d = _items(original, "paired")
    f = _items(fallback, "paired")
    events = {
        "D": d,
        "F": f,
        "lost": d - f,
        "gained": f - d,
        "mismatch": _items(fallback, "mismatch"),
    }
    return {
        **{k: len(items) for k, items in events.items()},
        **{
            k + "_items": [list(item) for item in sorted(items)]
            for k, items in events.items()
        },
    }


def evaluate(inputs, records, fallback):
    """Use the R347 pairing checks without requiring labels or initial choices."""
    if not inputs.keys() == records.keys() == fallback.keys():
        raise ValueError("different report sets")
    updated = {
        k: _fallback(inputs[k], record, fallback[k]) for k, record in records.items()
    }
    blank = dict.fromkeys(inputs)
    d = visibility.evaluate(inputs, records, blank, blank)
    f = visibility.evaluate(inputs, updated, blank, blank)
    return {stage: _cost(d[stage], f[stage]) for stage in ("early", "full")}
