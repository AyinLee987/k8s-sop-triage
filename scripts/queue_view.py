"""Generate the offline queue comparison. Never embed original messages or case paths."""

from pathlib import Path

from scripts import queue_score as scoring

h, need, s = scoring.h, scoring.need, scoring.s
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = s.DOC / "QUEUE_RESULTS.html"
TOKEN = "<!--DATA-->"
LABELS = (
    ("agent", "priority", "按模型优先级"),
    ("gap", "gap", "按前两名分差从小到大"),
    ("disagree", "disagree", "优先查与 BARO 首名不一致的工单"),
)


def project(pages, score):
    chosen = score["selection"]
    rows = score["cases"]
    need(rows.keys() == pages.keys())
    cases = {}
    for k in sorted(rows):
        r = rows[k]
        reg = r["first"] or {}
        cases[k] = {
            "first": reg.get("service"),
            "dispatch": reg.get("dispatch"),
            "priority": reg.get("priority"),
            "read": reg.get("read"),
            "plain": (r["plain"] or {}).get("service"),
            "extra": (r["extra"] or {}).get("service"),
            "truth": r["service"],
            "fault": r["fault"],
            "metrics": pages[k]["metrics"],
            "trace": pages[k]["trace"],
            "samples": pages[k]["samples"],
        }
    choices = []
    for label, source, title in LABELS:
        selected = chosen[source]
        need(
            set(selected) <= cases.keys()
            and len(set(selected)) == len(selected) == chosen["budget"]
        )
        hits = sum(
            row["extra" if k in selected else "plain"] == row["truth"]
            for k, row in cases.items()
        )
        need(hits == score["totals"][source]["hits"])
        choices.append({"id": label, "label": title, "selected": selected})
    return {"cases": cases, "policies": choices, "budget": chosen["budget"]}


def frames():
    return project(s.inputs(), scoring.verified()["score"])


def render(obj):
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(TOKEN) == 1 and obj)
    return template.replace(TOKEN, h.encode(obj).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
