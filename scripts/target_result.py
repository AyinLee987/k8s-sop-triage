"""R338. Measure target name transfer separately from overwriting a recorded handoff."""

from scripts import dispatch_archive as archive
from scripts import target_cost as cost
from scripts import target_picks as picks
from scripts.status_rank import compare

h, need = picks.h, picks.need
DOC = picks.DOC.with_name("TARGET_RESULTS.json")
DIGEST = "acd82996c2e1fb108338c3e483840e6e459f696b1da1511e793101d77f6de3e6"
RULES = (
    "emitter",
    "operation",
    "error_emitter",
    "increase",
    "frequent",
    "gated_emitter",
    "gated",
)
PAIRS = (
    ("emitter", "operation"),
    ("error_emitter", "increase"),
    ("operation", "increase"),
    ("operation", "frequent"),
    ("gated_emitter", "gated"),
)


def split_keys(data, labels):
    groups = {}

    def put(key, k):
        groups.setdefault(key, set()).add(k)

    for k, row in data.items():
        target = labels[k]["service"]
        group = labels[k]["fault"]
        c = row["choices"]
        put("all", k)
        put("relation/" + row["relation"], k)
        put("fault/" + group, k)
        put("service/" + target, k)
        put("exposed/" + str(target in row["exposed"]), k)
        indices = row["max_indices"]
        if indices and 0 not in indices:
            put("max_excludes_first", k)
        if c["operation"] and c["increase"] and c["operation"] != c["increase"]:
            put("target_changed", k)
        if row["gate"]:
            put("gate", k)
    return groups


def analyze(data, labels, rows):
    need(data.keys() == labels.keys() == rows.keys() and data)
    need(all(set(x["choices"]) == set(RULES) for x in data.values()))
    truth = {k: row["service"] for k, row in labels.items()}
    choices = {r: {k: x["choices"][r] for k, x in data.items()} for r in RULES}

    def group(keys):
        scores = {
            r: {
                "answered": sum(c[k] is not None for k in keys),
                "hits": sum(c[k] == truth[k] for k in keys),
            }
            for r, c in choices.items()
        }
        return {"n": len(keys), "scores": scores}

    def pairs(keys):
        def sub(d):
            return {k: d[k] for k in keys}

        results = {}
        for a, b in PAIRS:
            result = compare(sub(choices[a]), sub(choices[b]), sub(truth))
            # This stage has a separate decision rule based on damage to submitted drafts.
            result.pop("passed")
            results[a + "__" + b] = result
        return results

    sets = split_keys(data, labels)
    for name in (
        "max_excludes_first",
        "target_changed",
        "gate",
        "exposed/False",
        "exposed/True",
    ):
        sets.setdefault(name, set())
    replacements = {r: cost.calculate(rows, truth, c) for r, c in choices.items()}
    need(all(not r["unique"]["both"] for r in replacements.values()))
    return {
        "slices": {
            group_name: group(keys) for group_name, keys in sorted(sets.items())
        },
        "comparisons": {
            name: pairs(sets[name])
            for name in ("all", "max_excludes_first", "target_changed", "gate")
        },
        "replacements": replacements,
    }


def build():
    data = picks.verified()
    rows = archive.verified()["rows"]
    labels = archive.truth()
    need(len(data) == 90 and data.keys() == rows.keys() == labels.keys())
    return {
        "picks": picks.DIGEST,
        "archive": archive.DIGEST,
        "labels": archive.old.DIGEST,
        "result": analyze(data, labels, rows),
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and h.encode(doc) == h.encode(build()))
    return doc["result"]


if __name__ == "__main__":
    out = verified()
    print("n", *RULES)
    for name, row in out["slices"].items():
        print(
            name,
            row["n"],
            *[
                str(x["hits"]) + "/" + str(x["answered"])
                for x in row["scores"].values()
            ],
        )
    for rule, r in out["replacements"].items():
        print(
            rule,
            *(
                r["total"][k]
                for k in (
                    "send",
                    "covered",
                    "changed",
                    "gain",
                    "loss",
                    "still_wrong",
                    "original_hits",
                    "hits",
                )
            ),
            r["unique"]["gain"],
            len(r["unique"]["loss"]),
            r["advance"],
        )
