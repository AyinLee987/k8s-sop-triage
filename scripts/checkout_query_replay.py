"""R301. Apply only rules derived before opening the selected condition."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import checkout_handoff_score as score
from scripts import checkout_query_order as policy

h, need = score.h, score.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_QUERY_REPLAY.json"
DIGEST = "f87e1a3e19da58a4841a08da4e337bb2b4abf8349d3612460aff7853db7bead6"
POLICIES = ("preserve", "count", "all")


def apply(row, ask):
    if ask is None:
        return dict.fromkeys(POLICIES)
    return {k: policy.suggest(row["base"], row["relations"], ask, k) for k in POLICIES}


def evaluate(data):
    fixed = policy.check()["20"]["rows"]
    truth = score.contexts()
    lanes = {k: Counter() for k in POLICIES}
    groups = {}
    ledger = {}
    for batch, info in data["waves"].items():
        for i, (_, _, choice, answers) in score.samples(int(batch), info).items():
            row = fixed[i]
            proposal = apply(row, choice)
            _, target, ref = truth[i]
            need(row["base"] == ref["logs"])
            need((ref["C"], ref["M"]) in {(x[0], x[1]) for x in row["possible"]})
            current = score.mark(answers.get(choice), ref[choice or "logs"], target)
            detail = data["summary"]["table"][str(i)]
            bucket = groups.setdefault(row["relations"]["preserve"], Counter())
            bucket["records"] += 1
            bucket[str(choice)] += 1
            bucket["observed_saves"] += bool(detail["saves"])
            bucket["opposite"] += row["relations"]["opposite"]
            bucket["saves_with_opposite"] += (
                bool(detail["saves"]) and row["relations"]["opposite"]
            )
            bucket[detail["status"]] += 1
            ledger[str(i)] = proposal
            for metric, new in proposal.items():
                z = lanes[metric]
                z["changed"] += new != choice
                z["stopped"] += new == "logs" and choice != "logs"
                z["reads"] += new in ("C", "M")
                updated = score.mark(answers.get(new), ref[new or "logs"], target)
                z[score.change(current, updated)] += 1
                z["faithful"] += updated.get("faithful", 0)
                z["correct"] += updated.get("complete", 0)
                z["correct_points"] += updated.get("supported_points", 0)
                old = policy.known(ref[choice or "logs"])
                after = policy.known(ref[new or "logs"])
                z["lost_visible"] += len(old - after)
                z["new_visible"] += len(after - old)
                if metric == "preserve":
                    need(old <= after)
    return {
        "counts": {k: dict(v) for k, v in lanes.items()},
        "effects": {k: dict(v) for k, v in groups.items()},
        "ledger": ledger,
    }


def derive():
    return evaluate(score.check())


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and derive() == data)
    return data


if __name__ == "__main__":
    print(h.encode(check()["counts"]))
