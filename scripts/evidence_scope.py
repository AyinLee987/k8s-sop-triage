"""R361. Project visible names from sealed reader inputs without attaching any case labels."""

import json
import re
from collections import Counter

from scripts import probe_retention_result as prior

s, h, need = prior.r, prior.h, prior.need
p = s.p
DOC = s.DOC.with_name("EVIDENCE_SCOPE.json")
DIGEST = "cdb1e441e22ceceb560b2cafb7a61a2de5aeee5ac6fc58c44e332d2d78e0c140"
SUFFIX = r"(?:-\[ID\d+\]|-[0-9bcdfghjklmnpqrstvwxz]{8,10}(?:-[0-9bcdfghjklmnpqrstvwxz]{5})?)?"
PATTERNS = {
    n: re.compile(
        r"(?<![a-z0-9_-])" + re.escape(n) + SUFFIX + r"(?![a-z0-9_-])",
        re.IGNORECASE | re.ASCII,
    )
    for n in p.inp.NAMES
}


def identify(text):
    return sorted(n for n, rx in PATTERNS.items() if rx.search(text))


def inspect(row, name):
    need(name in PATTERNS)
    n = row["号"]
    tool = row.get("工具", "probe")
    if n >= p.PANEL:
        need(tool == "probe")
        obj = row["service"]
        return {
            "name": name,
            "ref": n,
            "digest": h.digest(row),
            "kind": "probe",
            "status": row["status"],
            "named": obj == name,
            "location": "panel" if obj == name else "none",
            "source": obj,
            "container": row["container"],
            "sidecar": False,
            "cross": False,
        }
    need(row["状态"] == "returned" and row["回包"])
    words = json.loads(row["参数"])["command"].split()
    need(tool == words[0])
    args = name in identify(row["参数"])
    body = any(name in identify(piece) for piece in row["回包"])
    source = container = None
    if tool == "logs":
        need(len(words) in (2, 3))
        names = identify(words[1])
        need(len(names) <= 1)
        source = names[0] if names else None
        container = words[2] if len(words) == 3 else None
    return {
        "name": name,
        "ref": n,
        "digest": h.digest(row),
        "kind": tool,
        "status": row["状态"],
        "named": args or body,
        "location": "both"
        if args and body
        else "body"
        if body
        else "args"
        if args
        else "none",
        "source": source,
        "container": container,
        "sidecar": container == "log-shipper",
        "cross": source is not None and source != name and body,
    }


def project(packet, vote):
    pages = packet["查询"] + packet["附表"]
    by_id = {a["号"]: a for a in pages}
    need(len(by_id) == len(pages))
    if vote is None:
        return None
    return [inspect(by_id[n], name) for name, n in vote["refs"].items()]


def stream(parent, jobs, sign, block):
    need(h.encode(block["part"]["jobs"]) == h.encode(jobs))
    texts = {}
    for j in jobs:
        input_file = h.get(parent / j / "input.json")
        need(input_file["model"] == h.EXECUTOR and input_file["effort"] == "high")
        texts[j] = input_file["prompt"]
    need(h.digest([jobs, texts]) == sign == block["part"]["seal"]["sign"])
    for j, ((case, run), value) in zip(
        jobs, p.intake.feedback.marks(block["part"]), strict=True
    ):
        need(jobs[j] == [case, run])
        packet = json.loads(texts[j].rsplit("\n", 1)[1])
        yield {
            "case": case,
            "run": run,
            "material": h.digest(texts[j]),
            "picks": project(packet, value),
        }


def collect(root):
    out = []
    for src, archive, folder, plan in [
        (s.old.DOC, s.old.DIGEST, root / s.s.FOLDER / "early", s.s.verified()),
        (prior.DOC, prior.DIGEST, root / s.FOLDER / "read", s.verified()),
    ]:
        data = h.get(src)
        need(h.digest(data) == archive)
        out.extend(stream(folder, plan["jobs"], plan["seal"]["sign"], data["block"]))
    return check(out)


def check(out):
    need(len(out) == 110)
    records = {(x["case"], x["run"]): x for x in out}
    need(len(records) == 110)
    for case in p.verified():
        for arm in "ABCEL":
            need(
                records[case, arm + "1"]["material"]
                == records[case, arm + "2"]["material"]
            )
        need(records[case, "E1"]["material"] == records[case, "C1"]["material"])
    return out


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return check(data)


if __name__ == "__main__":
    rows = verified()
    print(
        len(rows),
        Counter(item["location"] for row in rows for item in row["picks"] or []),
    )
