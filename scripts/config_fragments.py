"""Post-hoc lexical sensitivity check. No new gate or attribution of service ownership."""

from scripts import column_sessions as sessions
from scripts import config_window_audit as strict

h, need, src = sessions.h, sessions.need, sessions.v
DOC = strict.DOC.with_name("CONFIG_FRAGMENTS.json")
DIGEST = "cb994371c269859eab36693ad16b43415fe70423e58467d024cf86d37b61b78c"


def occurrences(parts, target):
    service, container, key, value = target
    found = []
    for part in parts:
        if value in part or key in part:
            found.append(
                [
                    key in part,
                    value in part,
                    service in part,
                    ('"' + container + '"') in part,
                ]
            )
    return found


def capture(raw, target, ref, meta, prior, record, fall, config):
    intro, early, full, cut, _ = src.inp.pages(raw)
    changed = {}
    version = {x["issued"]: x for x in record["pages"]}

    def rs(i, body, edited, query, selected):
        out = sessions.format_columns(body, edited, query, selected, version[i])
        changed[i] = (out["A"], out["D"], out["B"] if i in fall else out["D"])

    def metric(i, plain, shared):
        changed[i] = (plain, shared, shared)

    need(src.capture(raw, ref, meta, visit_versions=rs, visit_metric=metric) == prior)
    findings = []
    for item in full:
        i = item["号"]
        orig = item["回包"]
        views = changed.get(i, (orig, orig, orig))
        need(views[0] == orig)
        matches = [occurrences(parts, target) for parts in views]
        if any(matches):
            findings.append([i, item["批"], i in version, *matches])
    for arm in ("A", "D"):
        shown = [
            {**x, "回包": changed[x["号"]][int(arm == "D")]}
            if x["号"] in changed
            else x
            for x in early
        ]
        prompt = sessions.intake.prompt({"工单": intro, "early": shown}, "early", None)
        need(h.digest(prompt) == config["digest"][arm])
    return {"cut": cut, "events": findings}


def collect():
    audit = strict.verified()
    refs = src.q.verified()
    tables = sessions.cols.verified()
    previous = src.verified()
    meta = sessions.intake.verified()["pages"]
    plan = sessions.verified()["cases"]
    fallback = strict.scan.verified()
    targets = strict.targets()
    result = {}
    for _, group in src.q.priority.inputs():
        for k, raw in group:
            if k not in audit["marked"]:
                continue
            result[k] = capture(
                raw,
                targets[k.split("-")[0]],
                refs[k],
                meta[k],
                previous[k],
                tables[k],
                fallback[k]["fallback"],
                plan[k],
            )
    need(result.keys() == audit["marked"].keys())
    return {
        "strict": strict.DIGEST,
        "plan": sessions.DIGEST,
        "records": dict(sorted(result.items())),
    }


def summary(record, early):
    choices = {}
    for c, mode in enumerate("ADF", 3):
        rows = [row for row in record["events"] if not early or row[1] <= record["cut"]]
        choices[mode] = {
            name: sorted(
                {
                    x[0]
                    for x in rows
                    if any(all(bits[n] for n in codes) for bits in x[c])
                }
            )
            for name, codes in (
                ("key", [0]),
                ("value", [1]),
                ("both", [0, 1]),
                ("service", [0, 1, 2]),
                ("with_name", [0, 1, 2, 3]),
            )
        }
    return choices


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["strict"] == strict.DIGEST
        and doc["plan"] == sessions.DIGEST
    )
    return {
        phase: {k: summary(row, phase == "early") for k, row in doc["records"].items()}
        for phase in ("early", "full")
    }


if __name__ == "__main__":
    for phase, records in verified().items():
        for k, d in records.items():
            print(
                phase,
                k,
                [d[a]["both"] for a in "ADF"],
                d["A"]["service"],
                d["D"]["value"],
            )
