"""R402. Evaluate duration, status availability and lead margin on the frozen packet."""

from scripts import early_ranking as t
from scripts import early_ranking_score as metric
from scripts import source_disagreement_result as prior

h, need = t.h, t.need
DOC = t.DOC.with_name("EARLY_RANKING_RESULT.json")
DIGEST = "c88661fec20522f2842402e1ae7716bc24154eb949e432aa3e8e04bafcaac082"


def conditions(items, w, scores):
    windows = {k: v[w] for k, v in items.items()}

    def support(arm):
        first = {k: v["trace"][arm] for k, v in windows.items()}
        out = {
            name: sorted(k for k, p in first.items() if p.get(name))
            for name in ("fallback", "low")
        }
        out["partial"] = sorted(
            k for k, p in first.items() if p.get("known") != p.get("requests")
        )
        for name in ("fallback", "low", "partial"):
            out[name + "_switch"] = sorted(set(out[name]) & set(scores[arm]["switch"]))
        return out

    def compare(x, y):
        a, b = scores[x], scores[y]

        def different(field):
            return sorted(
                k
                for k, v in windows.items()
                if v["trace"][x].get(field) != v["trace"][y].get(field)
            )

        return {
            "pick": different("pick"),
            "second": different("second"),
            "changed_switch": sorted(set(a["switch"]) ^ set(b["switch"])),
            "net": b["combined"] - a["combined"],
        }

    return {
        "before": sum(v["spans"][0] for v in windows.values()),
        "after": sum(v["spans"][1] for v in windows.values()),
        "crossing": {
            f: {
                "spans": sum(v[f] for v in windows.values()),
                "cases": sum(v[f] > 0 for v in windows.values()),
            }
            for f in ("into_before", "into_after", "unfinished")
        },
        "metric_short": sorted(
            k for k, v in windows.items() if v["metric"]["samples"] != [600, int(w)]
        ),
        "leaders": {arm: support(arm) for arm in metric.ARMS},
        "contrasts": {
            f"{x}>{y}": compare(x, y)
            for x, y in (
                ("start_old", "start_known"),
                ("end_old", "end_known"),
                ("start_old", "end_old"),
                ("start_known", "end_known"),
                ("end_p90", "end_known"),
            )
        },
    }


def collect():
    items = t.verified()
    old = prior.verified()
    need(set(old["plans"]["std-top"]["policies"]["second"]["gain"]) == metric.ORIGINAL)
    scores = metric.score(items, old["labels"])
    return {
        "sources": [t.DIGEST, prior.DIGEST],
        "legacy_changed": sorted(
            k for k, v in items.items() if v["600"]["metric"]["legacy_changed"]
        ),
        "conditions": {
            w: conditions(items, w, scores["windows"][w]) for w in metric.WINDOWS
        },
        **scores,
    }


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


def render():
    from pathlib import Path

    page = (
        Path(__file__).with_name("early_ranking_view.html").read_text(encoding="utf8")
    )
    data = h.encode({"items": t.verified(), "labels": prior.verified()["labels"]})
    need(page.count("__DATA__") == 1 and "<" not in data)
    return page.replace("__DATA__", data)


if __name__ == "__main__":
    report = verified()
    for w, trial in report["windows"].items():
        v = trial[metric.MAIN]
        print(w, v["metric"], v["combined"], v["gain"], v["loss"])
    print(report["gate"])
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
