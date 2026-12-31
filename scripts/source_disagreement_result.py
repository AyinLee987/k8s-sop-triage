"""R401. Report feasibility, not a new model's ability to resolve a disagreement."""

from scripts import source_disagreement as t
from scripts import source_disagreement_score as s

h, need = t.h, t.need
DOC = t.DOC.with_name("SOURCE_DISAGREEMENT_RESULT.json")
DIGEST = "bd390c535d48bc2be3d14d84c36e83a1b1cd8d0dee6163fce2749a5e5af558fb"


def collect():
    items = t.verified()
    t.original.old.verified()
    d = h.get(t.original.old.DOC)
    need(h.digest(d) == t.original.old.DIGEST)
    visibility = {}
    for group in ("std", "raw", "drop"):
        absent = [k for k, v in items.items() if v[group]["original"] is None]
        changed = [
            k
            for k, v in items.items()
            if k not in absent and v[group]["original"] != v[group]["best"]
        ]
        visibility[group] = {"absent": absent, "changed": changed}
    return {
        "sources": [t.DIGEST, t.original.old.DIGEST],
        "visibility": visibility,
        "labels": d["truth"],
        **s.score(items, d["truth"]),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


if __name__ == "__main__":
    d = verified()
    for k, v in d["plans"].items():
        print(
            k,
            {n: len(z) for n, z in v["states"].items()},
            len(v["pairs"]),
            len(v["directions"]),
        )
    print("eligible", d["passed"])
