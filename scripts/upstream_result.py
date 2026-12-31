"""R343. Measure the opportunities to inspect an attribution, not implicit reasoning."""

from scripts import upstream_counts as counts
from scripts import upstream_scan as scan
from triage.boutique import SERVICES
from triage.redecision import require

h = scan.h
grades = scan.targets.grades
DOC = scan.DOC.with_name("UPSTREAM_RESULTS.json")
DIGEST = "833c990831c2cc89fe7e721ee96448baf87bc39f38d95f09e412ff4d27cadce4"


def simplify(case, row):
    return {
        "pass": row["pass"],
        "correct": sorted(scan.targets.answer(case, row)["correct"]),
        "extras": [
            {
                "kind": x["kind"],
                "service": x["object"] if x["object"] in SERVICES else None,
            }
            for x in row["extra"]
        ],
    }


def labels():
    previous = grades.verified()
    out = {}
    for group, items in scan.source.inputs():
        original = grades.original(group, dict(items))
        require(
            original
            == {
                k: {"pass": r["pass"], "strict": r["strict"]}
                for k, r in previous[group]["cases"].items()
            }
        )
        rows, key = grades.grading.load(
            grades.grading.REPO
            / "results"
            / "grading"
            / ("v4-" + group)
            / "grades_final.json"
        )
        for code, row in rows.items():
            case = grades.grading.question(code)
            name = f"{case}-r{key[code]['repeat']}"
            require(name not in out and row["pass"] == original[name]["pass"])
            out[name] = simplify(case, row)
    return dict(sorted(out.items()))


def opportunity(records):
    def time(t):
        return {
            "speech": sum(i >= t for x in records.values() for i in x["spoken"]),
            "speakers": sum(any(i >= t for i in x["spoken"]) for x in records.values()),
            "plans": sum(i >= t for x in records.values() for i in x["todos"]),
            "named": sum(
                any(
                    i >= t
                    for key in ("body", "alias")
                    for times in x["channels"][key].values()
                    for i in times
                )
                for x in records.values()
            ),
            "logs": sum(
                any(i >= t for times in x["channels"]["log"].values() for i in times)
                for x in records.values()
            ),
        }

    return {"all": time(1), "from_three": time(3)}


def assemble(records, refs):
    report = counts.evaluate(records, refs)
    report["window"] = opportunity(records)
    return {
        "mentions": scan.DIGEST,
        "grading": grades.DIGEST,
        "labels": refs,
        "result": report,
    }


def recover():
    records = scan.verified()
    require(h.digest(scan.freeze()) == scan.DIGEST)
    return assemble(records, labels())


def verified():
    doc = h.get(DOC)
    require(h.digest(doc) == DIGEST)
    require(h.encode(assemble(scan.verified(), doc["labels"])) == h.encode(doc))
    return doc["result"]


if __name__ == "__main__":
    result = verified()
    for k in ("window", "reports", "details", "extras", "advance"):
        print(k, result[k])
    for k in ("main", "peers", "correct"):
        print(k, {q: x["pairs"] for q, x in result[k].items()})
