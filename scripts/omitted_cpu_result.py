"""R432. Count opportunities to review omitted services, not additional passes."""

from collections import Counter

from scripts import omitted_cpu as t
from scripts import omitted_cpu_score as score

h, need = t.h, t.need
DOC = t.DOC.with_name("OMITTED_CPU_RESULT.json")
DIGEST = "2bc4a792991154bbb3e0a2133c276082061b69492586012a6a2b38efeed15017"


def collect():
    inputs = t.verified()
    labels = t.counters.r.s.labels(inputs["cases"])
    result = score.evaluate(inputs["cases"], labels)
    counts = Counter(
        v["window"] for rows in inputs["cases"].values() for v in rows.values()
    )
    sources = {}
    windows = t.counters.verified()
    for k, c in result["by_case"].items():
        if not c["picks"]["M"]:
            continue
        rows = {r["service"]: r for r in windows[k]["rows"]}
        checks = {}
        for name in c["picks"]["M"]:
            a = inputs["cases"][k][name]
            left, right = rows[name]["endpoints_ms"]
            need(
                left - 1 > a["start_ms"] and right + 1 <= inputs["when"][k]["first_ms"]
            )
            checks[name] = {
                "started_before_window_ms": round(left - a["start_ms"], 3),
                "end_before_first_ms": inputs["when"][k]["first_ms"] - right,
                "containers": a["containers"],
            }
        sources[k] = checks
    return {
        "input": t.DIGEST,
        "counts": dict(counts),
        "checks": sources,
        "score": result,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data


if __name__ == "__main__":
    data = verified()
    print(h.encode(data["score"]["groups"]["all"]))
    print(h.encode(data["score"]["gate"]))
    print(h.encode(data["checks"]))
