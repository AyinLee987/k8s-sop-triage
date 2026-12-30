"""Compare original and restored materials within fixed case, investigation and pass."""

from collections import Counter

from scripts import nic_context as n

h, need, q, s = n.h, n.need, n.q, n.prev
DOC = s.DOC.with_name("NIC_CONTEXT.json")
DIGEST = "6199d5c9689a145a6ef75e047de6ac9910d37da6195c5a23980763e339398526"
FIELDS = ("catalog", "network", "frontend")
MATCH = (
    ("previous", "base"),
    ("base", "logs"),
    ("base", "skills"),
    ("logs", "both"),
    ("skills", "both"),
    ("base", "both"),
)


def flags(row, net):
    v = row["marks"]
    if not v:
        return ["invalid"]
    labels = s.score(
        {**row, "citations": v["citations"], "verified_config": v["verified_config"]},
        net,
    )
    if v["catalog"] in ("path", "endpoint") and v["network"] == "confirmed":
        labels.append("network_localized")
    if v["catalog"] in ("endpoint", "path", "open"):
        labels.append("implicated")
    if any(
        origin == "log" and state in ("unique", "multiple")
        for origin, state in zip(v["origins"], v["citations"], strict=True)
    ):
        labels.append("cites_extra_log")
    return labels


def paired(a, b):
    if not a or not b:
        return ["missing"]
    return [k for k in FIELDS if a[k] != b[k]] or ["unchanged"]


def summarize(data):
    old = s.check()["rows"]
    need(data["rows"].keys() == n.design().keys())
    rows = {(case, a, r): data["rows"][j] for j, (case, a, r) in n.design().items()}
    rows.update(
        {
            (case, "previous", r): old[j]
            for j, (case, a, r) in q.design().items()
            if a == "original"
        }
    )
    groups = {}
    for group in ("FL04", "FL09"):
        keys = [(k, r) for k in q.CASES if k.startswith(group) for r in (1, 2)]
        need(len(keys) == 6)
        arms = {}
        for arm in n.ARMS:
            batch = [rows[k, arm, r] for k, r in keys]
            counts = Counter(x for row in batch for x in flags(row, group == "FL04"))
            cites = Counter(
                z for row in batch if (v := row["marks"]) for z in v["citations"]
            )
            arms[arm] = {"counts": dict(counts), "citations": dict(cites)}
        change = {}
        for a, b in MATCH:
            diff = Counter(
                z
                for k, r in keys
                for z in paired(rows[k, a, r]["marks"], rows[k, b, r]["marks"])
            )
            change[a + "-" + b] = dict(diff)
        groups[group] = {"arms": arms, "changes": change}
    usage = {}
    for arm in n.ARMS:
        use = [
            row["usage"] for (_, a, _), row in rows.items() if a == arm and row["usage"]
        ]
        usage[arm] = [sum(x) for x in zip(*use, strict=True)]
    return {
        "groups": groups,
        "usage": usage,
        "issues": dict(Counter(row["issue"] for row in data["rows"].values())),
    }


def recover(root):
    data = n.execute(root)
    return {**data, "score": summarize(data)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and summarize(data) == data["score"])
    return data
