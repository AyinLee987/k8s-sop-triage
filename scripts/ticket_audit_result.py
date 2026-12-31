"""R405. Jointly score both steps. Separate at-risk dispatches from tentative choices."""

from scripts import ticket_audit_run as run

t, h, need = run.t, run.h, run.need
previous = t.previous
first = previous.traces.first
DOC = t.DOC.with_name("TICKET_AUDIT_RESULT.json")
DIGEST = "6e482917890baee7a653a37986c953043bc947a58094e7be4f1ce8f49b38f59a"


def exposure(before, after, score):
    """Count when a first wrong release is even possible, without changing the gate."""
    risk = set(score["wrong_send"])
    groups = {}
    for count in range(3):
        keys = {
            k
            for k in score["common"]["ids"]
            if sum(r[k]["dispatch"] == "send" for r in (before, after)) == count
        }
        wrong = keys & risk
        ok = keys - risk
        rows = {}
        for method, m in score["metrics"].items():
            rows[method] = {
                "first_send": sorted(wrong.intersection(m["first_send"])),
                "false_send": sorted(ok.intersection(m["false_send"])),
            }
        if not count:
            need(not wrong and not any(row["false_send"] for row in rows.values()))
        groups[str(count)] = {
            "n": len(keys),
            "wrong": sorted(wrong),
            "without_wrong": sorted(ok),
            "methods": rows,
        }
    return groups


def compare(before, after, judgments, labels):
    score = t.scoring.score(before, after, judgments, labels)
    mistakes = set(score["errors"]["ids"])
    common = set(score["common"]["ids"])
    need(not any(score["invalid"].values()))
    checks = {"first": mistakes, "exact": mistakes, "false_error": common - mistakes}
    pairs = {}
    for method in ("J_service", "P_service"):
        same = {}
        for mark, keys in checks.items():
            direct = keys.intersection(score["metrics"]["direct"][mark])
            inferred = keys.intersection(score["metrics"][method][mark])
            same[mark] = {
                "n": len(keys),
                "direct_only": sorted(direct - inferred),
                "inferred_only": sorted(inferred - direct),
            }
        pairs[method] = same
    return {
        "score": score,
        "by_send_count": exposure(before, after, score),
        "pairs": pairs,
    }


def collect():
    replies, usage = run.verified()
    state = previous.verified()["score"]
    need(state["advance"] and sorted(replies) == state["eligible"])
    truth = first.verified()["labels"]
    before, _ = first.run.verified()
    after, _ = previous.run.verified()
    summary = compare(
        {k: before[k] for k in replies},
        {k: after[k]["A"] for k in replies},
        replies,
        {k: truth[k] for k in replies},
    )
    score = summary["score"]
    need(score["registered"] == len(replies))
    need(
        score["errors"]["ids"]
        == sorted(set(state["path_wrong"]).intersection(score["common"]["ids"]))
    )
    need(
        usage["valid"]
        == 2 * len(replies) - sum(len(v) for v in score["missing"].values())
    )
    return {
        "sources": [previous.DIGEST, run.DIGEST],
        "population": len(truth),
        "usage": usage,
        **summary,
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def render():
    return previous.view.render(
        previous.traces.verified(), previous.run.verified()[0], run.verified()[0]
    )


if __name__ == "__main__":
    print(verified()["usage"])
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
