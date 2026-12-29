"""R250. Keep visible attributions, cited revisions and whole-report V4 grades separate."""

from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path

from scripts import handoff_live as live

draft, grade, h, need = live.draft, live.grade, live.h, live.need
DOC = grade.prior.ROOT / "HANDOFF_LIVE.json"
DIGEST = "382b768d66af158abb3389a85785fcfea04893c5e40c3ec348a415e04b20d557"


def first_position(rows, topic, codes):
    """A disagreement before the first observed claim prevents unique localization."""
    if rows is None:
        return {"status": "no_draft"}
    for row in rows:
        if row[topic] in ("conflict", "missing"):
            return {"status": row[topic]}
        if row[topic] in codes:
            return {
                "status": "located",
                "region": row["source"],
                "number": row["index"],
                "code": row[topic],
            }
    return {"status": "absent"}


def earliest(rows, codes=("L", "M")):
    """Screen across all three topics. A location still needs factual review."""
    if rows is None:
        return {"status": "no_draft"}
    for row in rows:
        point = {"region": row["source"], "number": row["index"]}
        unknown = [t for t in draft.TOPICS if row[t] in ("conflict", "missing")]
        if unknown:
            return {"status": "unresolved", **point, "topics": unknown}
        topics = [t for t in draft.TOPICS if row[t] in codes]
        if topics:
            return {"status": "candidate", **point, "topics": topics}
    return {"status": "absent"}


def flags(rows, handoff):
    if rows is None:
        need(handoff["roles"] is None and handoff["changes"] is None)
    else:
        n = sum(row["source"] == "draft" for row in rows)
        need(len(handoff["roles"]) == n)
        if handoff["changes"] is not None:
            ix = [step[0] for step in handoff["changes"]]
            need(
                all(type(k) is int and 1 <= k <= n for k in ix)
                and ix == sorted(set(ix))
            )
    edits = handoff["changes"]
    out = {
        "earliest_placement": earliest(rows),
        "earliest_assertion": earliest(rows, ("M",)),
    }
    for t in draft.TOPICS:
        placement = first_position(rows, t, ("L", "M"))
        assertion = first_position(rows, t, ("M",))
        first_edit = None
        if edits is not None and placement.get("region") == "draft":
            first_edit = bool(edits and edits[0][0] == placement["number"])
        out[t] = {
            "placement": placement,
            "assertion": assertion,
            "first_revision_at_placement": first_edit,
        }
    return out


def report(data):
    need(data["closed"] == live.CLOSED and set(data["scenes"]) == set(draft.CASES))
    preliminary = draft.summarize(data["draft"])
    final = grade.summarize(data["grades"], **live.CHECKS)
    by_arm = {
        tuple(key): preliminary["agreement"][s] for s, key in draft.identities().items()
    }
    table = {}
    for case in draft.CASES:
        scene = data["scenes"][case]
        need(scene["wait"] >= 600 and set(scene["workers"]) == set(grade.ARMS))
        table[case] = {}
        for arm in grade.ARMS:
            worker = scene["workers"][arm]
            sealed = worker["handoff"]
            if arm == "A":
                need(not sealed["attempts"] and sealed["draft_ms"] is None)
                marks = None
            else:
                marks = flags(by_arm[case, arm], sealed)
            grades = [g["cases"][arm][case] for g in final["reads"]]
            if not worker["submitted"]:
                need(
                    all(
                        not g["success"] and g["state"] in ("timeout", "invalid")
                        for g in grades
                    )
                )
            table[case][arm] = {
                "queries": len(worker["calls"]),
                "seconds": worker["seconds"],
                "submitted": worker["submitted"],
                "timeout": worker["timeout"],
                "receipts": sealed,
                "draft_evidence": marks,
                "grades": grades,
            }
    return {"table": table, "draft": preliminary, "final": final}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return report(data)


def verify_tables(root):
    """Post-read audit of table membership, retaining the original V4 marks."""
    lab = root / "isolated250"
    states, answers = grade.intake(lab, **live.CHECKS)
    original = draft.packets(lab)
    packets = {tuple(pair): original[s] for s, pair in draft.identities().items()}
    n = 0
    for s, (case, arm) in grade.identities(**live.CHECKS).items():
        need(states[s] == "complete")
        text = answers[s]
        items = grade.diagnosis_block(text)[0]["root_causes"]
        expected = (
            [("primary", "boutique/Deployment/cartservice")]
            if case == "FV08"
            else [
                ("primary", "boutique/Deployment/frontend"),
                ("secondary", "boutique/Deployment/productcatalogservice"),
            ]
        )

        def table(rows):
            return [(row["role"], row["object"]) for row in rows]

        need(table(items) == expected)
        if case == "FV01":
            need("目录" in text.split("root_causes")[0])
            detail = items[1]["explains"]
            need(
                "429" in detail
                and any(v in detail for v in ("复现 0 次", "贡献约 0", "影响 0 次"))
            )
        else:
            need("广告" in text.split("root_causes")[0] and "260" in text)
        if arm != "A":
            rows = [v for v in packets[case, arm]["rows"] if v["source"] == "draft"]
            need(table(rows) == expected)
            if case == "FV01":
                detail = rows[1]["explains"]
                need(
                    "429" in detail
                    and any(v in detail for v in ("复现 0 次", "贡献约 0"))
                )
            n += 1
    need(n == 4)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(live.results(args.root.resolve()) == h.get(DOC))
        verify_tables(args.root.resolve())
    print(h.encode(check()))
