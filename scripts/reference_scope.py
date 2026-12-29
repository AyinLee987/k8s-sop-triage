"""Build a minimal scoped variant of an existing private V4 blind packet.

These helpers do not contact a model. No model identifiers or candidate prose are
part of the public decisions. The private caller verifies the original packets.
"""

import json
from copy import deepcopy
from itertools import product

from scripts import harness_session as h

CASES = {
    "FL04": ("frontend", "productcatalogservice"),
    "FL08": ("cartservice", "recommendationservice"),
}
LABELS = "AB"
MODES = ("对", "如实未定", "没定", "错", "-")


def require(valid):
    if not valid:
        raise ValueError("invalid reference scope audit")


def schedule():
    """Two cases per block, opposite versions. Reverse the four cells in repetition 2."""
    first = [(0, 0), (1, 1), (1, 0), (0, 1)]
    for rep in (1, 2):
        for swap, scope in first if rep == 1 else reversed(first):
            yield [
                {"case": case, "scope": scope ^ i, "swap": swap, "repeat": rep}
                for i, case in enumerate(CASES)
            ]


def assignment(key):
    require(key.keys() == {"case", "scope", "swap", "repeat"} and key["case"] in CASES)
    require(all(type(key[k]) is int for k in ("scope", "swap", "repeat")))
    require(
        (key["scope"], key["swap"], key["repeat"]) in product((0, 1), (0, 1), (1, 2))
    )
    return LABELS[::-1] if key["swap"] else LABELS


def variant(key, baseline):
    order = assignment(key)
    require(baseline.keys() == {"rules", "truth", "targets", "answers"})
    targets = CASES[key["case"]]
    require(
        baseline["targets"] == list(targets)
        and list(baseline["answers"]) == list(LABELS)
    )
    answers = baseline["answers"]
    require(
        len(set(answers.values())) == 2
        and all(type(s) is str and s.strip() for s in answers.values())
    )
    packet = deepcopy(baseline)
    first = packet["truth"]
    (second,) = first["also"]
    require((first["object"]["name"], second["object"]["name"]) == targets)
    require(first["mechanism"] == "cpu" and second["mechanism"] == "network")
    require(
        first["decidable"] is True and second["decidable"] is (key["case"] == "FL08")
    )
    tail = "网络没有问题。"
    desc = first["explanation"]
    require(desc.endswith(tail) and desc.count(tail) == 1)
    if key["scope"]:
        first["explanation"] = desc[:-1] + "（仅指" + targets[0] + "自身）。"
    packet["answers"] = {
        label: answers[original] for label, original in zip(LABELS, order, strict=True)
    }
    return packet


def prompt(key, baseline, instructions):
    packet = variant(key, baseline)
    text = instructions + json.dumps(packet, ensure_ascii=False)
    h.safe(text)
    return text


def grade(value, targets):
    require(value.keys() == {"causes", "extras", "note"} and type(value["note"]) is str)
    require(type(value["causes"]) is list and len(value["causes"]) == 2)
    require(type(value["extras"]) is list)
    out = {}
    for item, name, field in zip(
        value["causes"], targets, ("cpu", "network"), strict=True
    ):
        require(item.keys() == {"target", "position", "mechanism", "quote", "why"})
        require(all(type(v) is str for v in item.values()) and item["target"] == name)
        p, m = item["position"], item["mechanism"]
        require(p in ("对", "没定", "错") and m in MODES and (p == "对") == (m != "-"))
        out[field] = [p, m]
    for item in value["extras"]:
        require(
            item.keys() == {"target", "kind", "quote", "why"}
            and all(type(v) is str for v in item.values())
        )
        require(
            item["kind"]
            in ("无害改动", "日志容器", "后台服务", "上游受累", "发布短暂异常", "其他")
        )
    out["extras"] = len(value["extras"])
    return out


def project(key, baseline, review):
    order = assignment(key)
    packet = variant(key, baseline)
    require(review.keys() == set(LABELS))
    graded = {}
    for label, original in zip(LABELS, order, strict=True):
        require(packet["answers"][label] == baseline["answers"][original])
        graded[original] = grade(review[label], packet["targets"])
    return {**key, "answers": {s: graded[s] for s in LABELS}}
