"""R399. Score the blind audit without treating an order to recheck as a repair."""

from pathlib import Path

from scripts import override_audit_controls as controls
from scripts import override_audit_run as run
from scripts import override_audit_score as metric
from scripts import startup_review_result as former

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("OVERRIDE_AUDIT_RESULT.json")
DIGEST = "9a4897aa57064da3e99b0a3e2e4d249196aa36649b05cfb1ea394e83859df6e2"


def payload():
    actions, usage = run.verified()
    former.verified()
    old, _ = former.payload()
    features = t.verified()["features"]
    pages = {}
    answers = {}
    for k in sorted(features):
        page = old["pages"][k]
        pages[k] = {
            f: page[f] for f in ("case", "group", "first", "last", "real", "swap")
        }
        answers[k] = {}
        for arm in "BC":
            v = old["answers"][k][arm]
            need(v is not None)
            answers[k][arm] = {f: v[f] for f in ("pick", "wrong", "approve")}
    labels = {p["case"]: old["labels"][p["case"]] for p in pages.values()}
    need(pages.keys() == actions.keys() and len(labels) == 32)
    return {
        "pages": pages,
        "labels": labels,
        "answers": answers,
        "features": features,
        "actions": actions,
    }, usage


def limits(data):
    summary = {}
    for a in "BC":
        features = data["features"]
        summary[a] = {
            "no_logs": sorted(
                k for k, v in features.items() if v[a]["log_lines"] is None
            ),
            "zero_lines": sorted(
                k for k, v in features.items() if v[a]["log_lines"] == 0
            ),
            "unmapped_first": sorted(
                k for k, v in features.items() if v[a]["first"] is None
            ),
        }
    return summary


def collect():
    data, usage = payload()
    stats = metric.score(**data)
    ctrl = controls.controls(**data)
    main = stats["main"]
    need(
        main["ids"] == ctrl["wrong"]
        and main["passed"] == ctrl["rules"]["audit"]["split"]
    )
    need(main["passed_cases"] == ctrl["rules"]["audit"]["cases"])
    need(main["B"]["old_correct"] == main["C"]["old_incorrect"] == main["ids"])
    for arm in "BC":
        info = stats["groups"]["all"][arm]
        audit = ctrl["rules"]["audit"][arm]
        need(info["on_incorrect"]["keep"] == audit["miss"])
        need(sum(info["on_correct"][s] for s in metric.RECHECK) == audit["disturb"])
    return {
        "sources": [t.DIGEST, run.DIGEST, former.DIGEST],
        "usage": usage,
        "score": stats,
        "controls": ctrl,
        "observed": limits(data),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def render():
    data, _ = payload()
    template = (
        Path(__file__).with_name("override_audit_view.html").read_text(encoding="utf8")
    )
    text = h.encode(data)
    need("<" not in text and template.count("__DATA__") == 1)
    return template.replace("__DATA__", text)


if __name__ == "__main__":
    print(verified()["usage"])
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
