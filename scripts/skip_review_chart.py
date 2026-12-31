"""R364. Show where an avoided model call would forfeit a rescued report."""

from pathlib import Path

from scripts import skip_review_result as cost

DOC = cost.DOC.with_name("SKIP_REVIEW.html")
TAG = "<!--REVIEW-->"
h, need = cost.h, cost.need


def frames():
    saved = cost.verified()
    plans = cost.s.verified()
    previous = cost.previous.verified()["G"]["rows"]
    cases = {}
    for k, item in plans.items():
        row = previous[k]
        cases[k] = {
            **{field: item[field] for field in ("target", "claim", "direction", "arm")},
            "send": {"keep": False, **item["send"]},
            "tokens": saved["usage"].get(k, [[0, 0, 0], [0, 0, 0]]),
            "old": row["old"]["success"],
            "revised": [v["success"] for v in row["revisions"]],
            "take": row["plan"]["take"]["T"],
        }
    for a, stat in saved["groups"].items():
        for i in range(2):
            selected = [c for c in cases.values() if c["send"][a]]
            need(len(selected) == stat["count"])
            need(
                [sum(c["tokens"][i][j] for c in selected) for j in range(3)]
                == stat["tokens"][i]
            )
            for mode in ("all", "T"):
                ok = sum(
                    (
                        c["revised"][i]
                        if c["send"][a] and (mode == "all" or c["take"][i])
                        else c["old"]
                    )
                    == "yes"
                    for c in cases.values()
                )
                need(ok == stat[mode]["copies"][i])
    return {"cases": cases, "groups": saved["groups"], "matched": saved["matched"]}


def render():
    template = Path(__file__).with_name("skip_review.html").read_text(encoding="utf8")
    need(template.count(TAG) == 1)
    return template.replace(TAG, h.encode(frames()).replace("<", r"\u003c"))


if __name__ == "__main__":
    need(DOC.read_text(encoding="utf8") == render())
