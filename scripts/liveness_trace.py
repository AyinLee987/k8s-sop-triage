"""R352. Offline comparison of all service lists, probe readings and cited page numbers."""

import argparse
from pathlib import Path

from scripts import cited_page_result as citation
from scripts import evidence_scope_result as scope
from scripts import joint_receipts_result as joint
from scripts import liveness_result as result
from scripts import log_index_result as repeat
from scripts import pod_window_result as window
from scripts import probe_retention_result as retention
from scripts import release_checks as quota
from scripts import split_receipts_result as split

p, h, need = result.p, result.h, result.need
DOC = p.DOC.with_name("LIVENESS_TRACE.html")
TEMPLATE = Path(__file__).with_suffix(".html")
TAG = "<!--EARLY_READS-->"


def frames():
    first = repeat.verified()
    rerun = first["scores"]["arms"]
    changes = citation.verified()
    variant = citation.c.verified()["cases"]
    data = result.verified()
    late = retention.verified()
    restored = window.verified()
    pod_rows = window.s.source.verified()
    logbook = retention.r.verified()["full"]
    scores = data["scores"]["all"]["arms"]
    meta = p.verified()
    truth = result.sessions.labels(meta)
    probe = result.public()
    ledger = quota.source.verified()
    policy = quota.verified()["result"]["all"]
    rows = {}
    for k, pages in meta.items():
        reports = ledger[k]
        release = policy["budget"]["cases"][k]
        cuts = {
            name: [s["old"], s["server"], s["pod"]]
            for name, s in reports["services"].items()
            if s["drop"]
        }
        need(sorted(cuts) == release["services"] and reports["intact_drop"] == [])
        need(not reports["counters"])
        rows[k] = {
            "window": {
                "original": restored["original_claims"][k],
                "votes": {
                    code: [list(pair) for pair in value.items()]
                    if value is not None
                    else None
                    for code, value in restored["refs"][k].items()
                },
                "rows": pod_rows[k]["rows"],
                "rules": {
                    a: v["picks"][k]
                    for a, v in restored["scores"]["arms"].items()
                    if a.endswith(("_all", "_rank"))
                },
            },
            "follow": {
                "votes": late["refs"][k],
                "tools": logbook[k]["kinds"],
            },
            "quota": {
                "cuts": cuts,
                "pages": [
                    reports["requests"][op]["request"] for op in ("replicasets", "pods")
                ],
                "check": policy["C"]["rows"][k],
                "latest": {
                    n: v for n, v in release["latest"]["probability"].items() if v
                },
            },
            "tools": pages["kinds"],
            "ready": pages["opened_after_ms"],
            "rows": p.panels(probe[k], "C") if pages["available"] else [],
            "rules": pages["rules"],
            "votes": data["refs"][k],
            "gold": truth[k],
        }
        need(set(rows[k]["votes"]) == set(result.score.RUNS))
        if k in variant:
            changeset = changes["scores"]["cases"][k]
            rows[k]["change"] = {
                "cited": variant[k]["cited"],
                "control": variant[k]["control"],
                "votes": changes["refs"][k],
                "exact": {a: v["exact"] for a, v in changeset["arms"].items()},
            }
            for a, expected in rows[k]["change"]["exact"].items():
                choices = [changes["refs"][k][a + i] for i in "1234"]
                need(
                    sum(v is not None and v.keys() == truth[k].keys() for v in choices)
                    == expected
                )
        need(set(rows[k]["follow"]["votes"]) == {"E1", "E2", "L1", "L2"})
        need(rows[k]["follow"]["tools"][: len(pages["kinds"])] == pages["kinds"])
    # Verify both the raw choices and the three unions used by the browser.
    for method, grading in scores.items():
        original, extra = result.score.CONTROLS.get(method, (method, None))
        correct = []
        for k, row in rows.items():
            controls = row["rules"].get(extra, [])
            added = set(controls) if len(controls) == 1 else set()
            votes = [row["votes"][original + r] for r in "12"]
            if all(
                v is not None and {item[0] for item in v} | added == row["gold"].keys()
                for v in votes
            ):
                correct.append(k)
        need(correct == grading["exact_cases"])
    for arm, counts in late["scores"]["arms"].items():
        correct = []
        for k, row in rows.items():
            source = row["votes"] if arm == "C" else row["follow"]["votes"]
            votes = [source[arm + i] for i in "12"]
            if all(
                v is not None and {item[0] for item in v} == row["gold"].keys()
                for v in votes
            ):
                correct.append(k)
        need(correct == counts["exact_cases"])
    rows[repeat.s.CASE]["repeat"] = {k: v["exact"] for k, v in rerun.items()}
    for k, field, report in (
        (repeat.s.CASE, "replicate", first),
        (joint.s.CASE, "replicate", joint.verified()),
        (split.s.CASE, "split", split.verified()),
    ):
        grades = report["scores"]["arms"]
        n = len(report["refs"]) // len(grades)
        cells = {}
        for arm, counts in grades.items():
            cells[arm] = [report["refs"][arm + str(i)] for i in range(1, n + 1)]
            need(
                sum(v is not None and v.keys() == truth[k].keys() for v in cells[arm])
                == counts["exact"]
            )
        rows[k][field] = cells
    scope.verified()
    for a, values in restored["scores"]["arms"].items():
        exact = []
        for k, row in rows.items():
            data = row["window"]
            if a in data["rules"]:
                pair = data["rules"][a]
            else:
                votes = [data["votes"][a + i] for i in "12"]
                pair = [None if v is None else [n for n, _ in v] for v in votes]
                need(pair == values["picks"][k])
            if all(v is not None and set(v) == truth[k].keys() for v in pair):
                exact.append(k)
        need(exact == values["exact"])
    for report in scope.e.verified() + [
        {"case": k, "picks": v} for k, v in restored["sources"].items()
    ]:
        row = rows[report["case"]]
        info = row.setdefault("sources", {})
        for x in report["picks"] or []:
            key = f"{x['ref']}/{x['name']}"
            item = {
                f: x[f] for f in ("source", "container", "location", "kind", "status")
            }
            need(info.setdefault(key, item) == item)
    return rows


def render(data):
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(TAG) == 1)
    return template.replace(TAG, h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--create", action="store_true")
    artifact = render(frames())
    if cli.parse_args().create:
        with DOC.open("x", encoding="utf8", newline="\n") as out:
            out.write(artifact)
    need(DOC.read_text(encoding="utf8") == artifact)
