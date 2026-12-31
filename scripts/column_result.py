"""R348. Recompute service comparisons and classify citations only after the reads."""

from collections import Counter

from scripts import column_audit as audit
from scripts import column_score as score
from scripts import column_sessions as sessions
from scripts import quota_signal
from scripts import relay_checkpoint as first

h, need = sessions.h, sessions.need
DOC = sessions.DOC.with_name("COLUMN_RESULTS.json")
DIGEST = "3ffdee84ffeee33e300de0ce3fc817344f6bf376263b46d192e3cd9c3a9777b9"


def cited(doc, record, arm, service, issued, connected):
    """A displayed source may contribute to a join. This does not imply the model made it."""
    col = audit.vis.VIEWS.index(arm)
    rows = {}
    for kind in ("rs", "readings"):
        rows[kind] = [
            row
            for row, flags in zip(doc[kind], record[kind], strict=True)
            if row[0][1] <= record["cut"]
            and row[1] == service
            and flags[col] is not None
        ]
    state, evidence = quota_signal.merge(rows["rs"])
    new = evidence["version"] if state == "drop" else None
    rs = [row for row in rows["rs"] if row[0][0] == issued]
    metrics = [row for row in rows["readings"] if row[0][0] == issued]
    need(not rs or not metrics)
    if rs:
        supporting = any(
            any(
                r[3].get(field) is not None
                for field in ("copies", "rev", "created", "limit")
            )
            for r in rs
        )
        return (
            ("paired_rs" if connected else "drop_rs")
            if supporting and new
            else "other_rs"
        )
    if metrics:
        positive = [r for r in metrics if r[3] and r[4]]
        if connected and new and any(r[2] == new for r in positive):
            return "paired_metric"
        return "positive_metric" if positive else "other_metric"
    return "no_intact_target_row"


def citations(block, final, targets, layer, records, inputs):
    counts = {a: Counter() for a in score.ARMS}
    detail = {}
    for (key, run), entry in sessions.intake.feedback.marks(block["part"]):
        service = targets[key]
        if not service:
            continue
        arm = run[0]
        issued = None
        if entry is None:
            state = "invalid"
        elif service not in entry["refs"]:
            state = "absent"
        else:
            issued = entry["refs"][service]
            hit = layer["details"][key]["services"][service]["paired"][arm]
            state = cited(inputs[key], records[key], arm, service, issued, hit)
        counts[arm][state] += 1
        detail.setdefault(key, {})[run] = [issued, state]
        need((issued is not None) == (service in (final[key][run] or [])))
    return {
        "counts": {k: dict(sorted(v.items())) for k, v in counts.items()},
        "detail": dict(sorted(detail.items())),
    }


def assemble(block):
    plan = sessions.verified()
    final = sessions.values(block, plan)
    baseline = first.verified()
    previous = audit.verified()["result"]
    targets = audit.prev.cpu.cpu(final, baseline)
    current = score.evaluate(final, baseline["truth"], targets, previous["recovered"])
    refs = citations(
        block,
        final,
        targets,
        previous["early"],
        audit.pages.verified(),
        audit.pages.q.verified(),
    )
    return {
        "plan": sessions.DIGEST,
        "labels": first.DIGEST,
        "history": audit.DIGEST,
        "block": block,
        "usage": first.cost.cost(block),
        "comparison": current,
        "references": refs,
    }


def recover(root):
    return assemble(sessions.execute(root))


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and h.encode(obj) == h.encode(assemble(obj["block"])))
    return obj


if __name__ == "__main__":
    obj = verified()
    x = obj["comparison"]
    print(obj["usage"], x["advance"])
    for k, v in x["arms"].items():
        print(
            k, {j: a for j, a in v.items() if type(a) is int}, v["lengths"], v["groups"]
        )
    for a, v in x["vs"].items():
        print(
            a,
            v["gain_cases"],
            v["loss_cases"],
            v["improved"],
            v["declined"],
            v["exact"]["net"],
            v["added_extra"],
            v["lost_other"],
            v["passed"],
        )
    print(obj["references"]["counts"])
