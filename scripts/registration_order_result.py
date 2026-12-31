"""R431. Verify both keyed blocks before evaluating changes in the order of display."""

from collections import Counter

from scripts import change_review_result as earlier
from scripts import registration_order_run as run
from scripts import registration_order_score as score

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("REGISTRATION_ORDER_RESULT.json")
DIGEST = "b4dbe9944be4d5324195896287f380c317af2eb174a25672a684be37188fb94a"


def calculate(choices, registrations, truth):
    details = score.evaluate(choices, registrations, truth)
    counts = {}
    for a in score.ARMS:
        counts[a] = []
        for i in range(2):
            joint = Counter()
            states = Counter()
            for k, case in details["cases"].items():
                row = case[a][i]
                if row is None:
                    joint["invalid"] += 1
                    continue
                need(row["service"] == choices[k][a][i]["service"])
                states[row["wrong"]] += 1
                joint["valid"] += 1
                joint["chose_second"] += row["service"] == registrations[k][1]
                joint["chose_first"] += row["service"] == registrations[k][0]
                for field in score.MEASURES:
                    joint[field] += row[field]
                if case["expected"] == "both":
                    joint["doubles"] += 1
                    joint["double_exact"] += row["exact"]
                    joint["double_joint"] += row["joint"]
            counts[a].append({"claims": dict(states), "score": dict(joint)})
    return {"score": details, "counts": counts}


def collect():
    manifest = t.verified()
    rows, cost = run.verified()
    old = earlier.verified()["score"]
    regs = manifest["registrations"]
    labels = earlier.previous.first.verified()["labels"]
    need(sorted(regs) == old["common"]["ids"])
    first = earlier.previous.first.run.verified()[0]
    second = earlier.previous.previous.run.verified()[0]
    need(
        all(
            pair == [first[k]["service"], second[k]["A"]["service"]]
            for k, pair in regs.items()
        )
    )
    truth = {k: labels[k]["service"] for k in regs}
    return {
        "run": run.DIGEST,
        "prior": earlier.DIGEST,
        "usage": cost,
        **calculate(rows, regs, truth),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data


if __name__ == "__main__":
    data = verified()
    print(h.encode(data["usage"]))
    print(h.encode(data["counts"]))
    print(h.encode({k: v for k, v in data["score"].items() if k != "cases"}))
