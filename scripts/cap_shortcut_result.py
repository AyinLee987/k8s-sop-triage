"""R354. Compare frozen configuration-only predictions to the CPU subset, never the FT rows."""

from itertools import takewhile

import yaml

from scripts import cap_shortcut as s
from scripts import cap_shortcut_score as score

h, need = s.h, s.need
DOC = s.DOC.with_name("CAP_AUDIT.json")
DIGEST = "4a14d37897d8872522c4750ea5c5b9901c2a30b3802032ffc72c8b741f3c4427"


def targets(keys):
    with (s.BASE / "scenarios/boutique_v4.yaml").open(encoding="utf8") as stream:
        document = "".join(
            takewhile(lambda line: not line.startswith("- id: FT"), stream)
        )
    rows = yaml.safe_load(document)["scenarios"]
    truth = {}
    for row in rows:
        case = row["id"]
        need(case in keys and case not in truth)
        answer = row["answer"]
        names = [
            t["object"]["name"]
            for t in [answer, *answer.get("also", [])]
            if t["mechanism"] == "cpu"
        ]
        need(len(names) == len(set(names)) and set(names) <= set(s.source.inp.NAMES))
        truth[case] = sorted(names)
    need(truth.keys() == keys)
    return truth


def audit(cases, truth):
    results = score.evaluate(cases, truth)
    counts = []
    for k, item in sorted(cases.items()):
        for name, values in item["active"].items():
            if "server" in values and values["server"] is not None:
                counts.append([k, name, values["server"], name in truth[k]])
    return {
        "result": results,
        "cpu_truth": truth,
        "lower_non_cpu": [row[:3] for row in counts if row[2] <= s.CAP and not row[3]],
        "higher_cpu": [row[:3] for row in counts if row[2] > s.CAP and row[3]],
        "checked_server_count": len(counts),
        "unknown_targets": [
            [k, name]
            for k, v in sorted(truth.items())
            for name in v
            if cases[k]["active"].get(name, {}).get("server") is None
        ],
    }


def build():
    cases = s.verified()
    return {"source": s.DIGEST, **audit(cases, targets(cases.keys()))}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(build()))
    return data


if __name__ == "__main__":
    data = verified()
    result = data["result"]
    for key in ("discovery", "validation", "all"):
        row = result[key]
        print(
            key,
            row["cpu"]["n"],
            row["no_cpu"]["n"],
            {
                k: [v[a] for a in ("exact", "hit", "miss", "extra", "unknown")]
                for k, v in row["methods"].items()
            },
        )
    print(result["gate"], result["reused"], result["novel"], result["templates"]["n"])
    print(data["lower_non_cpu"], data["higher_cpu"], data["unknown_targets"])
