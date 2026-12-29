"""R167 studies on fictional service priorities, without a model."""

from copy import deepcopy

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414

from scripts import checkout_receiver_outcomes as score

hand = score.hand


def trial(source):
    first, later = hand.design()
    data = {"records": {}, "votes": {}}
    for part, plan in zip(score.PARTS, (first, later), strict=True):
        block = {}
        for key in plan:
            proof = {
                "events": hand.h.digest([part, key]),
                "status": 0,
                "usage": {"tokens": 16, "cached": 2, "output": 10, "seconds": 1.2},
            }
            out = (
                "首稿"
                if part == "drafts"
                else {
                    "notes": ["下一步", "取证", "复查"],
                    "final": "交接",
                    "checks": [],
                }
            )
            block[key] = {"proof": proof, "response": out}
        data["records"][part] = block
        reads = {k: {"pick": "GG", "basis": "00", "risks": []} for k in plan}
        comparisons = {}
        if part == "branches":
            for k, (d, arm) in later.items():
                if arm != "C":
                    continue
                stage, order = first[d]
                code = hand.obs.choice.ORDER[stage - 1]
                hit = {"L": "A", "M": "B"}.get(code)
                if hit:
                    lane = "甲乙"[order.index(hit)]
                    sentence = (
                        f"{lane}路先查结算入口，其探针均超过25毫秒，其他服务均未超过。"
                    )
                    block[k]["response"]["notes"][0] = sentence
                    comparisons[k + lane] = [sentence, "其他服务"]
                    reads[k]["pick"] = "".join("L" if k == hit else "G" for k in order)
                    reads[k]["basis"] = "".join("1" if k == hit else "0" for k in order)
        packet = hand.prefix(hand.source(source), data["records"], part)
        data["votes"][part] = {
            "prefix": hand.h.digest(packet),
            "readers": [deepcopy(reads), deepcopy(reads)],
            "final": reads,
            "comparisons": comparisons,
        }
    return data


def test_unmasking_mirrored_routes_and_evidence(source):
    data = trial(source)
    old = deepcopy(data)
    summary = score.summarize(data, source)
    assert data == old and summary["usage"]["sessions"] == 44
    assert summary["differences"]["branches"]["pick"] == 0
    results = summary["results"]
    assert results["strict_gains"] == ["2A", "3B", "9B", "10A"]
    assert results["checkout"]["-C"] == 4 and results["no_risk_gate"]
    assert results["arms"]["C"]["hits"] == {"D": 0, "L": 4, "T": 0}
    assert results["arms"]["C"]["other_routes"] == {"G": 12}


@pytest.mark.parametrize(
    "variant",
    ["repeated", "earlier", "preserved", "no_reason", "reverse", "caution", "unknown"],
)
def test_strict_switches_and_safety(variant, source):
    table = score.unmask(trial(source)["votes"])
    r = table[2]
    if variant == "no_reason":
        r["comparison"] = False
    elif variant == "caution":
        table[-1]["risks"] = "0001"
    else:
        r["picks"] = {
            "repeated": "GLGL",
            "earlier": "LGGL",
            "preserved": "GGLL",
            "reverse": "GGLG",
            "unknown": "UGGL",
        }[variant]
    summary = score.contrast(table)
    assert len(summary["strict_gains"]) == (4 if variant == "caution" else 3)
    assert summary["no_risk_gate"] == (variant not in ("reverse", "caution"))


@pytest.mark.parametrize(
    "field",
    [
        "prefix",
        "choice",
        "basis",
        "quote",
        "duplicate",
        "input",
        "anchor",
        "missing",
        "comparator",
    ],
)
def test_bad_ballot_packet_and_anchors(source, field):
    data = trial(source)
    part = data["votes"]["drafts"]
    response = data["records"]["branches"]["01"]["response"]
    if field == "prefix":
        part["prefix"] = "changed"
    elif field == "choice":
        part["readers"][1]["02"]["pick"] = "SS"
    elif field == "basis":
        part["final"]["02"].update(pick="LL", basis="11")
    elif field == "quote":
        part["final"]["02"]["risks"] = [["双", "不存在", "证据"]]
    elif field == "duplicate":
        records = data["records"]["drafts"]
        records["01"]["proof"] = records["02"]["proof"]
    elif field == "input":
        response["notes"][0] = "不同的候选内容"
    elif field == "missing":
        data["votes"]["branches"].pop("comparisons")
    elif field == "comparator":
        next(iter(data["votes"]["branches"]["comparisons"].values()))[1] = "不存在"
    else:
        response["checks"] = [
            {"i": 2, "j": 1, "x": "拼接", "y": "说明", "anchored": True}
        ]
    with pytest.raises(ValueError):
        score.summarize(data, source)
