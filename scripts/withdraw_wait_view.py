"""R422. Publish paired intent and the four displayed endpoints, without raw text."""

from pathlib import Path

from scripts import handoff_phase_view as html
from scripts import withdraw_wait_result as result

t, need = result.t, result.need
DOC = t.DOC.with_suffix(".html")
TEMPLATE = Path(__file__).with_suffix(".html")


def summary(row):
    return {k: row[k] for k in ("service", "dispatch")} if row else None


def intervals(p):
    return [[p[w]["追踪总数"], *p[w]["上下界"]] for w in ("前窗", "后窗")]


def project(panels, answers, truth):
    need(panels.keys() == answers.keys() and panels.keys() <= truth.keys())
    return [
        {
            "id": k,
            "target": truth[k]["service"],
            "fault": truth[k]["fault"],
            "F": intervals(panel),
            "W": intervals(t.less(panel)),
            "answers": {a: summary(answers[k][a]) for a in t.ARMS},
        }
        for k, panel in sorted(panels.items())
    ]


def export():
    result.verified()
    answers, _ = result.run.verified()
    return project(
        t.source.verified()["panels"], answers, result.reference.verified()["labels"]
    )


def render():
    return html.embed(TEMPLATE.read_text(encoding="utf8"), export())


if __name__ == "__main__":
    DOC.write_text(render(), encoding="utf8", newline="\n")
