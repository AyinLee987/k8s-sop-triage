"""R391. Join injection times after the proposals have been sealed."""

from collections import Counter
from pathlib import Path

from scripts import first_alert as a
from scripts import startup_review as reviews
from scripts import startup_window_result as reference

h, need = a.h, a.need
DOC = a.DOC.with_name("FIRST_ALERT_RESULT.json")
DIGEST = "31257811e2a2b85eb7504c6269cb81e8e8432ac8f06d9f64202323a73178a272"
METHODS = ("emitter", "rpc", *a.SHIFTS, "agreement")


def labels(clock):
    data = a.verified()
    need(h.digest(clock) == data["clock"])
    rows = a.index(a.traces.Reader(), ["inject_time", "root_cause_service", "fault"])
    out = {}
    for k, r in rows.items():
        out[k] = {
            "target": r["root_cause_service"],
            "delta": None if clock[k] is None else clock[k] - r["inject_time"],
            "fault": r["fault"],
        }
    return out


def choice(item):
    act = {name: item["trigger"][name]["pick"] for name in ("emitter", "rpc")}
    act.update({name: item["windows"][name]["pick"] for name in a.SHIFTS})
    act["agreement"] = act["rpc"] if act["rpc"] == act["now"] else None
    return act


def timing(item, delta):
    ages = item["trigger"]["first_errors"]
    need((delta is None) == (not ages))
    if not ages:
        return "none"
    if delta <= 0:
        return "early"
    return "mixed" if ages[0] + delta < 0 else "after"


def compare(picks, truth, dispatches):
    offered = {k: s for k, s in picks.items() if s}
    eligible = {k: s for k, s in offered.items() if truth[k]["delta"] > 0}
    hit = {k for k, s in eligible.items() if s == truth[k]["target"]}
    errors = {k for k, s in eligible.items() if s != truth[k]["target"]}
    improved = []
    damaged = []
    addressed = []
    for key, v in dispatches.items():
        k = v["case"]
        if k not in eligible:
            continue
        addressed.append(key)
        correct = v["last"]["service"] == truth[k]["target"]
        if not correct and k in hit:
            improved.append(key)
        if correct and k in errors:
            damaged.append(key)
    return {
        "total": len(picks),
        "offered": len(offered),
        "early": sorted(offered.keys() - eligible.keys()),
        "hit": sorted(hit),
        "wrong": sorted(errors),
        "sent": len(addressed),
        "gains": sorted(improved),
        "losses": sorted(damaged),
        "gain_cases": sorted({dispatches[k]["case"] for k in improved}),
        "loss_cases": sorted({dispatches[k]["case"] for k in damaged}),
    }


def score(cases, truth, dispatches):
    need(cases.keys() == truth.keys())
    picks = {k: choice(p) for k, p in cases.items()}
    times = {k: timing(p, truth[k]["delta"]) for k, p in cases.items()}

    def table(keys):
        return {
            m: compare({k: picks[k][m] for k in keys}, truth, dispatches)
            for m in METHODS
        }

    common = {
        name: table([k for k, row in picks.items() if row[name] and row["rpc"]])
        for name in ("emitter", *a.SHIFTS)
    }
    return {
        "alerts": dict(sorted(Counter(times.values()).items())),
        "times": times,
        "all": table(cases),
        "common": common,
    }


def report(truth):
    cases = a.verified()["cases"]
    refs = reference.verified()["labels"]
    need(all(v["target"] == refs[k] for k, v in truth.items()))
    pages = {k: p for k, p in reviews.verified()["pages"].items() if p["group"] in "TM"}
    need(
        len(pages) == 41
        and all(p["last"]["dispatch"] == "send" for p in pages.values())
    )
    return {
        "source": [a.DIGEST, reference.DIGEST, reviews.DIGEST],
        "labels": truth,
        "score": score(cases, truth, pages),
    }


def collect(clock):
    return report(labels(clock))


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == report(data["labels"]))
    return data


def render():
    template = (
        Path(__file__).with_name("first_alert_view.html").read_text(encoding="utf8")
    )
    content = h.encode({"cases": a.verified()["cases"], "labels": verified()["labels"]})
    need("<" not in content and template.count("__DATA__") == 1)
    return template.replace("__DATA__", content)


if __name__ == "__main__":
    a.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
    print(verified()["score"]["alerts"])
