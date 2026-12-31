"""R338. Apply the pre-existing operation baseline without using labels or prior replies."""

from collections import Counter

from scripts import rpc_tables as t

h, need = t.h, t.need
DOC = t.q.DOC / "TARGET_PICKS.json"
DIGEST = "1495d4b04737b6cf854d4889bd23f6c09a7a2794b5bff2bae301cab4b74ca6d4"


def rose(a, b):
    """Require at least ten percentage points, by exact cross multiplication."""
    if a is None or b is None or a[1] is None or b[1] is None or min(a[0], b[0]) < 30:
        return False
    return 10 * (b[1] * a[0] - a[1] * b[0]) >= a[0] * b[0]


def records(trace):
    def to_list(r):
        return None if not r else [r["requests"], r.get("errors"), None]

    return [
        [
            r["service"],
            r["operation"],
            to_list(r["before"]),
            to_list(r["after"]),
            r["change"],
        ]
        for r in trace
    ]


def select(rows, names):
    base = t.simple(rows, names, {})
    emitter = base["emitter"]
    target = base["operation"]
    bucket = (
        "unmapped" if target is None else ("same" if target == emitter else "different")
    )
    gate = rose(rows[0][2], rows[0][3])
    counts = Counter()
    deltas = []
    for i, (svc, op, a, b, _) in enumerate(rows):
        service = t.mapping(op, names)
        if service is not None:
            counts[service] += 1
        if a and b and a[1] is not None and b[1] is not None:
            deltas.append((b[1] - a[1], svc, i))
    best = max((v for v, _, _ in deltas), default=0)
    maxima = [i for v, _, i in deltas if best > 0 and v == best]
    choices = {
        "emitter": emitter,
        "operation": target,
        "error_emitter": t.peak([(v, key) for v, key, _ in deltas]),
        "increase": base["increase"],
        "frequent": t.peak([(n, key) for key, n in counts.items()]),
        "gated_emitter": emitter if gate else None,
        "gated": target if gate else None,
    }
    return {
        "relation": bucket,
        "gate": gate,
        "max_indices": maxima,
        "exposed": sorted(counts),
        "choices": choices,
    }


def build():
    names = t.keys()
    pages = t.q.inputs()
    need(all(row["services"] == names for row in pages.values()))
    return {
        "source": t.q.INPUT,
        "names": names,
        "picks": {
            k: select(records(row["trace"]), names) for k, row in sorted(pages.items())
        },
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and h.encode(data) == h.encode(build()))
    return data["picks"]
