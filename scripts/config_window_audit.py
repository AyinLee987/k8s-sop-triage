"""R349. Separate losses of complete assignments from surviving text fragments."""

from collections import Counter

import yaml

from scripts import config_fallback as fallback
from scripts import config_window as scan

h, need = scan.h, scan.need
DOC = scan.DOC.with_name("CONFIG_WINDOW_AUDIT.json")
DIGEST = "b744136285bc422ccb01b851c23136f753e7f22e290dce9d1ccae98891949409"
TARGETS = {
    "FL05": ("checkoutservice", "PAYMENT_SERVICE_ADDR"),
    "FL09": ("productcatalogservice", "EXTRA_LATENCY"),
}


def targets():
    scenario = DOC.parent.parent / "scenarios" / "boutique_v4.yaml"
    entries = yaml.safe_load(scenario.read_text(encoding="utf8"))["scenarios"]
    expected = {}
    for obj in entries:
        k = obj["id"]
        if k in TARGETS:
            service, env = TARGETS[k]
            expected[k] = (
                service,
                "server",
                env,
                obj["release"]["changes"][service]["env"][env],
            )
    need(expected.keys() == TARGETS.keys())
    return expected


def match(private):
    labels = targets()
    return {
        k: sorted(
            str(n) for n, item in cells.items() if item == labels[k.split("-")[0]]
        )
        for k, cells in private.items()
        if k.split("-")[0] in labels
    }


def states(record, early):
    def allowed(n):
        return not early or record["turns"][str(n)] <= record["cut"]

    cells = {}
    for i, item in record["cells"].items():
        events = [e for e in item["events"] if allowed(e[0])]
        if not events:
            continue
        possible = [mode for n, mode in item["possible"] if allowed(n)]
        whole = any(e[2] for e in events)
        any_value = any(x in ("both", "value") for x in possible)
        cells[i] = {
            "raw": True,
            "clean": any(e[1] for e in events),
            "visible": whole,
            "fallback": any(e[3] for e in events),
            "strict_loss": whole and not any_value,
            "fragment": any(e[4] == "both" for e in events) and not whole,
            "alternate": any_value,
            "alternate_both": "both" in possible,
            "requests": sorted({e[0] for e in events}),
        }
    return cells


def layer(records, marked, early):
    by_case = {k: states(row, early) for k, row in records.items()}
    items = {}
    for key in (
        "raw",
        "clean",
        "visible",
        "fallback",
        "strict_loss",
        "fragment",
        "alternate",
        "alternate_both",
    ):
        ids = [k for k, rows in by_case.items() for x in rows.values() if x[key]]
        items[key] = [len(ids), len(set(ids)), len({k.split("-")[0] for k in ids})]
    examples = {}
    for k, chosen in marked.items():
        need(
            set(chosen) <= records[k]["cells"].keys()
            and len(set(chosen)) == len(chosen)
        )
        service, env = TARGETS[k.split("-")[0]]
        for i in chosen:
            cell = records[k]["cells"][i]
            need(cell["service"] == service and cell["key"] == scan.ALLOWED[env])
        examples[k] = {i: by_case[k][i] for i in chosen if i in by_case[k]}
    at_risk = [
        k
        for k, values in examples.items()
        if any(x["strict_loss"] for x in values.values())
    ]
    fb = sum(
        1
        for row in records.values()
        for n in row["fallback"]
        if not early or row["turns"][str(n)] <= row["cut"]
    )
    unknown = Counter()
    for rec in records.values():
        for n, fields in rec["unknown"].items():
            if not early or rec["turns"][n] <= rec["cut"]:
                unknown.update(fields)
    return {
        "items": items,
        "targets": examples,
        "strict": at_risk,
        "fallback_pages": fb,
        "unknown": dict(sorted(unknown.items())),
    }


def decision(early, impact):
    return len({k.split("-")[0] for k in early["strict"]}) >= 2 and impact["lost"] > 0


def assemble(marked):
    data = scan.verified()
    need(sorted(marked) == sorted(k for k in data if k.split("-")[0] in TARGETS))
    costs = fallback.evaluate(
        scan.src.q.verified(),
        scan.cols.verified(),
        {k: r["fallback"] for k, r in data.items()},
    )
    early = layer(data, marked, True)
    full = layer(data, marked, False)
    labels = targets()
    return {
        "source": scan.DIGEST,
        "labels": h.digest(labels),
        "marked": marked,
        "early": early,
        "full": full,
        "impact": costs,
        "extend": decision(early, costs["early"]),
    }


def recover():
    bound, private = scan.collect()
    need(h.digest(bound) == scan.DIGEST)
    return assemble(match(private))


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and assemble(doc["marked"]) == doc)
    return doc


if __name__ == "__main__":
    doc = verified()
    for phase in ("early", "full"):
        layer_data = doc[phase]
        print(
            phase,
            layer_data["items"],
            layer_data["unknown"],
            layer_data["fallback_pages"],
        )
        print({k: v for k, v in doc["impact"][phase].items() if type(v) is int})
        print(layer_data["targets"])
    print("extend", doc["extend"])
