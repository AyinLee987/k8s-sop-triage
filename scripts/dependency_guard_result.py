"""R397. Audit contradictory suggestions without treating holds as mistaken sends."""

from pathlib import Path

from scripts import alert_transfer_result as q
from scripts import dependency_guard as t
from scripts import dependency_guard_score as policy
from scripts import first_alert_result as u
from scripts import rpc_result as rpc

h, need = t.h, t.need
DOC = t.DOC.with_name("DEPENDENCY_GUARD_RESULT.json")
DIGEST = "c2c27c78dc9b16d9fd4defa754f43e8ff05320d993b9f8ca35e7f42571d001a7"


def decisions(events):
    rpc.verified()
    raw = h.get(rpc.DOC)
    need(h.digest(raw) == rpc.DIGEST)
    current, _, _ = rpc.stitch(raw["last"])
    queue = q.d.verified()["rows"]
    values = {}

    def attach(j, k, mark):
        need(mark and j not in values)
        values[j] = {
            "case": k,
            "service": mark["service"],
            "dispatch": mark["dispatch"],
        }

    for k in sorted(events):
        if k in current:
            for mode in ("T", "M"):
                attach(k + mode, k, current[k][mode + "L"])
        else:
            attach(k, k, queue[k]["A1"])
    sent = {
        j: page
        for j, page in u.reviews.verified()["pages"].items()
        if page["group"] in "TM"
    }
    need(
        {j for j, x in values.items() if j.startswith("u") and x["dispatch"] == "send"}
        == sent.keys()
    )
    for j, page in sent.items():
        need(values[j]["service"] == page["last"]["service"])
    need(len(values) == 80)
    return values


def labels():
    return {**q.verified()["labels"], **u.verified()["labels"]}


def collect():
    events = t.verified()
    report = policy.score(events, decisions(events), labels())
    for name, reference in (
        ("q", q.verified()["total"]["all"]["rpc"]),
        ("u", u.verified()["score"]["all"]["rpc"]),
    ):
        s = report["groups"][name]["send"]
        need(not s["nonpositive"]["n"])
        for key, field, metric in (
            ("gains", "gain", "interface_hit"),
            ("losses", "harm", "old_hit"),
        ):
            expected = sorted(
                j
                for j, row in report["rows"].items()
                if row["case"].startswith(name)
                and row["dispatch"] == "send"
                and row["pair"]
                and row[metric]
            )
            need(expected == reference[key])
            need(len(reference[key]) == s["policies"]["interface"][field])
    return {"sources": [t.DIGEST, rpc.DIGEST, q.d.DIGEST, q.DIGEST, u.DIGEST], **report}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def render():
    template = (
        Path(__file__)
        .with_name("dependency_guard_view.html")
        .read_text(encoding="utf8")
    )
    events = t.verified()
    targets = labels()
    props = {
        "rows": verified()["rows"],
        "labels": {k: targets[k]["target"] for k in events},
        "events": events,
    }
    text = h.encode(props)
    need(template.count("__DATA__") == 1 and "<" not in text)
    return template.replace("__DATA__", text)


if __name__ == "__main__":
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
