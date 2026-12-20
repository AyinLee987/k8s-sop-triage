"""Same-author review with a fixed or draft-dependent hypothetical checkout completion."""

from __future__ import annotations

import json
from pathlib import Path

from triage.holmes_io import parse_object
from triage.redecision import digest, require

from . import checkout_challenge as experiment
from . import checkout_self_review as form

SAMPLE = Path(__file__).resolve().parents[2] / "tests/fixtures/checkout_revisions.json"
TASKS = (
    (0, 12, (2, 4), (1, 5, 6)),
    (7, 4, (1, 3, 6), (2, 5)),
    (11, 6, (3, 4, 8), (2, 3, 4)),
    (9, 8, (2, 5, 8), (1, 4, 6)),
    (10, 11, (2, 4, 6, 8), (2, 4, 6, 8)),
    (4, 7, (1, 2, 3, 4), (2, 3, 6, 7)),
    (6, 12, (1, 4, 5, 6), (1, 2, 3, 8)),
    (8, 9, (2, 4, 7, 8), (2, 3, 5, 6)),
)
IDS = ((46281, 85247), (39415, 27156), (70318, 16749), (32758, 62549))
ARMS = experiment.ARMS
_BLOCK = (
    "工单 U、V 独立，以上格式分别适用。最终只交一行 JSON，外层两个键 U、V，值分别是该工单要求的完整对象。"
)


def assignment():
    return {key: (i, a) for i, ids in enumerate(IDS) for key, a in zip(ids, ARMS, strict=True)}


def pair(index):
    return form.build_pair(3, True, *TASKS[index])


def block(i):
    return zip("UV", (2 * i, 2 * i + 1), strict=True)


def start(i):
    path = " ".join(form.TAGS[k] for k in form.lab.methods(3))
    parts = [form._JOB, f"每笔各有 3 行商品，依次经过 {path}。"]
    for tag, index in block(i):
        a, b = pair(index)
        parts.append(f"工单 {tag}\n前一笔。{form._timeline(a)}\n后一笔。{form._timeline(b)}")
    return "\n\n".join([*parts, form._FORMAT, _BLOCK])


def review(i, arm, draft):
    require(type(draft) is dict and draft.keys() == {"U", "V"})
    parts = [form._REVIEW]
    for tag, index in block(i):
        plan = experiment.format_review(*pair(index), draft[tag], arm)
        parts.append("工单 " + tag + "\n" + plan)
    return "\n\n".join([*parts, form._FORMAT, _BLOCK])


def prepare(folder):
    folder.mkdir(exist_ok=False)
    for key, (i, _) in assignment().items():
        d = folder / str(key)
        d.mkdir()
        (d / "draft.txt").write_text(start(i), encoding="utf8", newline="\n")


def release(folder, drafts):
    require(drafts.keys() == assignment().keys())
    materials = {key: review(i, arm, drafts[key]) for key, (i, arm) in assignment().items()}
    for key, text in materials.items():
        with (folder / str(key) / "review.txt").open("x", encoding="utf8", newline="\n") as f:
            f.write(text)


def stamp(key, draft):
    i, arm = assignment()[key]
    return digest([start(i), review(i, arm, draft)])


def summarize(sample):
    require(type(sample) is dict and sample.keys() == {"model", "effort", "runs"})
    require(sample["model"] == "gpt-6.2-sol" and sample["effort"] == "ultra")
    deck = assignment()
    require(type(sample["runs"]) is list and len(sample["runs"]) == len(deck))
    scores = {}
    for row in sample["runs"]:
        require(type(row) is dict and row.keys() == {"id", "digest", "draft", "review"})
        key = row["id"]
        require(type(key) is int and key in deck)
        i, arm = deck.pop(key)
        require(all(type(row[s]) is dict and row[s].keys() == {"U", "V"} for s in ("draft", "review")))
        require(row["digest"] == stamp(key, row["draft"]))
        for tag, index in block(i):
            first, last = row["draft"][tag], row["review"][tag]
            views = pair(index)
            target = form.answer_for(*views)
            result = form.evaluate_against(target, first, last)
            all_issues = experiment.critic.review(*views, first)["issues"]
            require({k: set(v) for k, v in all_issues.items()} == form.differences(target, first))
            a, b = [experiment.format_review(*views, first, mode) for mode in ARMS]
            result["could_change"] = a != b
            result["changed_supplement"] = arm == "targeted" and a != b
            result["multiple_fields"] = len(all_issues) > 1
            result["lead_repaired"] = not result["initial_lead"] and result["final_lead"]
            result["lead_regression"] = result["initial_lead"] and not result["final_lead"]
            scores[index, arm] = result
    output = {}
    shared = []
    for arm in ARMS:
        stats = [scores[j, arm] for j in range(len(TASKS))]
        output[arm] = {k: sum(v[k] for v in stats) for k in stats[0] if k != "first_error"}
        output[arm]["first_errors"] = "".join(v["first_error"] for v in stats)
    for j in range(len(TASKS)):
        a, b = [scores[j, arm]["first_error"] for arm in ARMS]
        if a == b and a != "-":
            shared.append(j)
    return {**output, "same_first_field": shared}


if __name__ == "__main__":
    print(json.dumps(summarize(parse_object(SAMPLE.read_bytes())), sort_keys=True))
