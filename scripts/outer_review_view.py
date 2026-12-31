"""R421. Export paired measurements and response audit status without model explanations."""

from pathlib import Path

from scripts import handoff_phase_view as html
from scripts import outer_review_activity as audit
from scripts import outer_review_result as result

t, need = result.t, result.need
DOC = t.DOC.with_suffix(".html")
TEMPLATE = Path(__file__).with_suffix(".html")


def note(value):
    return {k: value[k] for k in ("service", "dispatch")} if value else None


def project(plan, history, replies, activity):
    first, second, labels, top, chosen = history
    output = []
    issues = {}
    for j, (k, a) in plan["stages"]["one"]["jobs"].items():
        if replies[k][a] is None:
            info = activity[j]
            issues.setdefault(k, {})[a] = (
                "追问后未通过审计"
                if info["first_tool"] == "request_user_input_async"
                else "无有效答卷"
            )
    for k, p in sorted(plan["panels"].items()):
        sides = [[p[w]["追踪总数"], *p[w]["上下界"]] for w in ("前窗", "后窗")]
        output.append(
            {
                "id": k,
                "route": p["接口"],
                "top": top[k],
                "target": labels[k]["service"],
                "eligible": k in chosen,
                "before": sides[0],
                "after": sides[1],
                "first": note(first[k]),
                "second": note(second[k]),
                "one": {a: note(v) for a, v in replies[k].items()},
                "two": None,
                "issues": issues.get(k, {}),
            }
        )
    return output


def export():
    plan = t.verified()
    replies = result.run.verified()[0]
    report = result.verified()
    need(not report["score"]["advance"])
    return project(
        plan, result.history(sorted(replies)), replies, audit.verified()["items"]
    )


def render():
    return html.embed(TEMPLATE.read_text(encoding="utf8"), export())


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
