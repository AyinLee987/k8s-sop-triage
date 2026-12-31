"""R370. Verify the public paired inputs and summarize registered actions without grading."""

from scripts import receipt_audit as audit
from scripts import receipt_grade as grade

h, need = grade.h, grade.need
DOC = audit.previous.archived.DOC


def claims(case, arm):
    """Compare only a confirmed mechanism. Uncertainty neither gains nor loses credit."""
    point = arm["checkpoint"]
    item = point["statement"]
    if not item or item["status"] != "confirmed":
        return None
    truth = grade.q.grade._truth(case)
    expected = {x["object"]["name"]: x["mechanism"] for x in truth}
    who = item["service"]
    match = expected.get(who)
    verdict = (
        "different_target"
        if match is None
        else "same"
        if match == item["mechanism"]
        else "different_mechanism"
    )
    kept = None
    if arm["roots"] is not None:
        kept = any(
            names == [who] and kind == item["mechanism"]
            for names, _, kind in arm["roots"]
        )
    return {
        "service": who,
        "mechanism": item["mechanism"],
        "key": verdict,
        "checklist_retained": kept,
        "later_success": bool(point["after_ok"]),
    }


def check_arm(name, row):
    stats = row["queries"]
    n = stats["calls"]
    need(0 <= stats["failed"] <= n <= 32 and 0 <= row["elapsed"] <= 720)
    need(row["submitted"] == (row["report"] is not None))
    point = row["checkpoint"]
    step = point["trigger"]
    receipt = point["registered"]
    after = point["after"]
    need(0 <= point["after_ok"] <= after <= n)
    if step is None:
        need(not receipt and point["remaining"] is None and after == 0)
    else:
        need(1 <= step <= n and point["remaining"] == 32 - step and after == n - step)
        need(point["page_bytes"] > 0 and point["page_digest"])
        if name != "A" and (after or row["submitted"]):
            need(receipt)
    need(not receipt or name != "A")
    need(receipt == (point["to_receipt_s"] is not None))
    need(
        bool(after) == (point["first"] is not None) == (point["to_next_s"] is not None)
    )
    if after and receipt:
        need(0 <= point["to_receipt_s"] <= point["to_next_s"])
    item = point["statement"]
    need((item is not None) == (name == "C" and receipt))
    if item:
        need(all(item[k] in choices for k, choices in audit.gate.OPTIONS.items()))
        sure = item["status"] == "confirmed"
        need(all((item[k] != "unknown") == sure for k in ("service", "mechanism")))
        need((item["quote"] is not None) == bool(item["pages"]) == bool(item["length"]))
        need(
            (item["status"] == "open" and not item["length"])
            or 12 <= item["length"] <= 240
        )
        need(all(1 <= i <= step for i in item["pages"]))
        plan = item["next"]
        expected = (
            None
            if plan == "unknown"
            else (not after)
            if plan == "none"
            else point["first"] == plan
        )
        need(item["next_matches"] is expected)


def check_steps(row):
    point = row["checkpoint"]
    seq = row["steps"]
    need(len(seq) == row["queries"]["calls"])
    need(sum(state != "ok" for *_, state in seq) == row["queries"]["failed"])
    t = 0
    for start, end, action, target, state in seq:
        need(t <= start <= end and state in ("ok", "missing", "error"))
        need(action in audit.history.log.ALLOWED)
        need(target in audit.gate.SERVICES + ["unknown", "resource"])
        t = end
    step = point["trigger"]
    if step:
        need(
            seq[step - 1][1] == point["at_s"]
            and seq[step - 1][2:] == ["logs", "frontend", "ok"]
        )
        need(point["after_ok"] == sum(state == "ok" for *_, state in seq[step:]))
        if point["after"]:
            need(
                point["first"] == seq[step][3]
                and point["first_ok"] is (seq[step][4] == "ok")
            )
            need(abs(point["to_next_s"] - (seq[step][0] - seq[step - 1][1])) < 0.002)
    if point["statement"]:
        need(all(seq[i - 1][4] == "ok" for i in point["statement"]["pages"]))
