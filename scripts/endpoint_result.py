"""R351. Count at most once per investigation, role and service across all eligible returns."""

from collections import Counter, defaultdict

from scripts import endpoint_input as src
from scripts import relay_checkpoint as registered

h, need = src.h, src.need
DOC = src.DOC.with_name("ENDPOINT_RESULTS.json")
DIGEST = "2102b19ec3963f2306162a374b5c8104a8ac116652460ef9d2e39d40d2cdf5f8"
SCOPE = {
    "envelope": {"before"},
    "since": {"before", "after"},
    "all": {"before", "after", "older", "unknown"},
    "older": {"older"},
    "later": {"after"},
    "uncertain": {"unknown"},
}
ROLES = (
    "probe",
    "caller",
    "target",
    "wrapper",
    "elapsed",
    "timed_target",
    "strict",
    "expanded",
)
PRIORITY = ("masked", "trimmed", "key", "whole")


def labels():
    truth = registered.verified()["truth"]
    targets = {}
    for k, answers in truth.items():
        rows = registered.source._truth(k.split("-")[0])
        need(answers == [o["object"]["name"] for o in rows])
        targets[k] = {
            name: o["mechanism"] for name, o in zip(answers, rows, strict=True)
        }
    return targets


def observations(pages):
    for page in pages:
        for hit in page.get("hits", ()):
            if page["type"] == "events":
                yield "probe", hit["service"], page["issued"], hit
                continue
            timing = hit["kind"] == "latency"
            yield "elapsed" if timing else "caller", page["source"], page["issued"], hit
            if hit["target"]:
                yield (
                    "timed_target" if timing else "target",
                    hit["target"],
                    page["issued"],
                    hit,
                )
            if hit["via"]:
                need(not timing and not hit["target"])
                yield "wrapper", hit["via"], page["issued"], hit


def inventory(pages, ages):
    index = defaultdict(lambda: defaultdict(list))
    for role, service, issued, hit in observations(pages):
        need(service in src.inp.NAMES and hit["age"] in SCOPE["all"])
        if hit["age"] not in ages:
            continue
        keys = [role]
        if role in ("probe", "target"):
            keys.append("strict")
        if role in ("probe", "target", "wrapper"):
            keys.append("expanded")
        for field in keys:
            index[service][field].append((issued, hit["visible"]))
    return index


def best(options):
    return max((q for _, q in options), key=PRIORITY.index, default=None)


def stage(pages, options):
    """If nothing matches, distinguish queries, successful returns and pre-existing limits."""
    if options:
        return best(options)
    if not pages:
        return "no_request"
    returned = [p for p in pages if p["state"] == "returned"]
    if not returned:
        return "no_return"
    return "limited" if any(p["clipped"] for p in returned) else "no_match"


def review(pages, name, index):
    out = {}
    for role in ROLES:
        slots = index.get(role, [])
        if slots:
            out[role] = {
                v: sorted({n for n, visible in slots if visible == v})
                for v in PRIORITY
                if any(s == v for _, s in slots)
            }
    events = [p for p in pages if p["type"] == "events"]
    logs = [p for p in pages if p["type"] == "logs"]
    own = [p for p in logs if p["source"] == name]
    return {
        "signals": out,
        "stage": {
            "probe": stage(events, index.get("probe")),
            "caller": stage(own, index.get("caller")),
            "target": stage(logs, index.get("target")),
            "wrapper": stage(logs, index.get("wrapper")),
            "elapsed": stage(own, index.get("elapsed")),
        },
    }


def summary(rows):
    result = {"opportunities": len(rows)}
    for role in ROLES:
        states = Counter(best(index.get(role, ())) for _, _, index in rows)
        any_raw = sum(states[q] for q in PRIORITY)
        result[role] = {
            "raw": any_raw,
            "whole": states["whole"],
            "readable": states["key"] + states["whole"],
            "lost": states["masked"] + states["trimmed"],
        }
    return result


def evaluate(records, targets, early):
    need(records.keys() == targets.keys())
    prefixes = {
        k: [p for p in r["pages"] if not early or p["turn"] <= r["cut"]]
        for k, r in records.items()
    }
    all_pages = [p for pages in prefixes.values() for p in pages]
    details = {}
    totals = {}
    for kind in ("logs", "events"):
        pages = [p for p in all_pages if p["type"] == kind]
        successful = [p for p in pages if p["state"] == "returned"]
        kinds = Counter()
        for p in successful:
            for hit in p["hits"]:
                kinds[hit["kind"] + "_" + hit["age"]] += hit["count"]
        totals[kind] = {
            "issued": len(pages),
            "returned": len(successful),
            "rows": sum(p["rows"] for p in successful),
            "clipped": sum(p["clipped"] for p in successful),
            "short": sum(p["short"] for p in successful),
            "unbound": sum(p.get("unknown", 0) for p in successful),
            "observations": dict(kinds),
        }
    scopes = {}
    for scope, ages in SCOPE.items():
        pools = defaultdict(list)
        losses = {}
        for k, pages in prefixes.items():
            table = inventory(pages, ages)
            gold = targets[k]
            network = "network" in gold.values()
            for name in src.inp.NAMES:
                slots = table.get(name, {})
                item = (k, name, slots)
                if gold.get(name) == "network":
                    pool = "dual" if len(gold) > 1 else "single"
                    pools[pool].append(item)
                    pools["network"].append(item)
                    need(k not in losses)
                    losses[k] = slots
                    if scope in ("envelope", "since", "all"):
                        details.setdefault(k, {"service": name, "group": pool})[
                            scope
                        ] = review(pages, name, slots)
                elif name not in gold:
                    pools["non_target"].append(item)
                else:
                    pools["other_truth"].append(item)
                if not network:
                    pools["no_network"].append(item)
        tests = {}
        for key in ("probe", "target", "strict", "expanded"):
            lost = sorted(
                k
                for k, slots in losses.items()
                if best(slots.get(key, ())) in ("masked", "trimmed")
            )
            questions = sorted({k.split("-")[0] for k in lost})
            tests[key] = {
                "lost": lost,
                "questions": questions,
                "two_questions": len(questions) >= 2,
            }
        controls = {}
        for label in ("no_network", "non_target"):
            controls[label] = {
                role: {
                    "raw": len({k for k, _, i in pools[label] if i.get(role)}),
                    "readable": len(
                        {
                            k
                            for k, _, i in pools[label]
                            if best(i.get(role, ())) in ("key", "whole")
                        }
                    ),
                }
                for role in ROLES
            }
        scopes[scope] = {
            "groups": {k: summary(rows) for k, rows in pools.items()},
            "reports": controls,
            "test": tests,
        }
    return {"counts": totals, "scopes": scopes, "details": details}


def build():
    records = src.verified()
    targets = labels()
    return {
        "observations": src.DIGEST,
        "labels": registered.DIGEST,
        "early": evaluate(records, targets, True),
        "full": evaluate(records, targets, False),
    }


if __name__ == "__main__":
    data = build()
    need(h.digest(data) == DIGEST == h.digest(h.get(DOC)))
    for name in ("early", "full"):
        for scope in ("envelope", "since", "all"):
            print(name, scope, h.encode(data[name]["scopes"][scope]["test"]))
