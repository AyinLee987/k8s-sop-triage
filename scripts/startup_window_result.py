"""Compare startup-only selection and sensitivity with fixed, previously scored tasks."""

from collections import Counter
from pathlib import Path

from scripts import commitment_result as prior
from scripts import startup_window as t

h, need = t.h, t.need
DOC = t.DOC.with_name("STARTUP_WINDOW_RESULT.json")
DIGEST = "bcc6a8ae09068f21c2ae0742a1b0a9d7dde21dcff291ef847bcc7a60cfa7e88c"


def by_method(items, targets, method):
    why = Counter()
    selected = {}
    hits = []
    for k, obs in items.items():
        v = obs["choices"][method]
        why[obs["reasons"][method]] += 1
        if v:
            selected[k] = v
            if targets[k] == v:
                hits.append(k)
    return {
        "n": len(items),
        "reasons": dict(sorted(why.items())),
        "coverage": len(selected),
        "hit": len(hits),
        "hits": sorted(hits),
        "misses": sorted(set(selected) - set(hits)),
        "targets": dict(sorted(Counter(targets[k] for k in hits).items())),
    }


def outcome(items, targets):
    summary = {m: by_method(items, targets, m) for m in t.RULES}
    changes = {}
    for k, item in items.items():
        eff = item.get("effect")
        if not eff:
            continue
        changes[k] = {
            "bounds_score": eff["limit0"]["score"] != eff["limit1"]["score"],
            "bounds_pick": eff["limit0"]["pick"] != eff["limit1"]["pick"],
        }
        for mode in ("drop", "random"):
            part = eff[mode]
            changes[k][mode] = {
                "deleted": part["removed"],
                "deleted_hits": part["removed_hits"],
                "score": part["score"] != eff["base"]["score"],
                "pick": part["pick"] != eff["base"]["pick"],
                "unusable": part["score"] is None,
                "lost": part["score"] is None and eff["base"]["score"] is not None,
            }
    main = summary["main"]
    return {
        "methods": summary,
        "qualifies": len(main["targets"]) >= 2
        and main["hit"] > max(summary[m]["hit"] for m in ("early", "late")),
        "changes": changes,
    }


def collect():
    tickets = t.verified()
    labels = {k: s for k, s in prior.references().items() if k in tickets}
    need(labels.keys() == tickets.keys())
    groups = {
        p: outcome({k: v for k, v in tickets.items() if k.startswith(p)}, labels)
        for p in ("u", "q")
    }
    return {
        "inputs": [t.DIGEST, prior.t.old.old.DIGEST, prior.rpc.references.DIGEST],
        "labels": labels,
        "groups": groups,
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def render():
    labels = verified()["labels"]
    tickets = t.verified()
    data = {
        k: {
            "target": labels[k],
            "ticket": {f: v[f] for f in ("windows", "choices", "reasons")},
        }
        for k, v in tickets.items()
    }
    template = (
        Path(__file__).with_name("startup_window_view.html").read_text(encoding="utf8")
    )
    block = h.encode(data)
    need(template.count("__DATA__") == 1 and "<" not in block)
    return template.replace("__DATA__", block)


if __name__ == "__main__":
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
    for key, info in verified()["groups"].items():
        print(key, h.encode(info["methods"]["main"]))
