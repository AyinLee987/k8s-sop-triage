"""R290. Synthetic paired grades for the six-arm endpoint cue comparison."""

import json
from copy import deepcopy

import pytest

from scripts import endpoint_cue_score as s
from scripts import history_regrade as grade


def mark(case, *labels, extra=False):
    targets = s.TARGETS[case]
    labels = labels or [("对", "对")] * len(targets)
    causes = [
        {"target": name, "position": p, "mechanism": m, "quote": "", "why": ""}
        for (name, _, _), (p, m) in zip(targets, labels, strict=True)
    ]
    extras = [{"target": "x", "kind": "其他", "quote": "", "why": ""}] if extra else []
    return grade.inspect(case, {"causes": causes, "extras": extras, "note": ""})


def drafts(case, *labels, **kwargs):
    return [[mark(case, *labels, **kwargs) for _ in range(2)] for _ in range(2)]


@pytest.fixture
def marks():
    return {k: {arm: drafts(k) for arm in s.ARMS} for k in s.CASES}


def test_frozen_targets_and_paired_totals(marks):
    assert s.ARMS == ("A", "A+", "B", "B+", "C", "C+")
    for k in s.CASES:
        assert s.TARGETS[k] == tuple(
            (t["object"]["name"], t["mechanism"], t["decidable"])
            for t in grade._truth(k)
        )
    for i, arm in enumerate(s.ARMS):
        for k in s.CASES[:i]:
            marks[k][arm] = drafts(k, *[("错", "-")] * len(s.TARGETS[k]))
    original = deepcopy(marks)
    report = s.summarize(marks)
    assert marks == original and json.loads(json.dumps(report)) == report
    assert set(report["comparisons"]) == {
        "A+ vs C",
        "C+ vs B+",
        "A+ vs A",
        "B+ vs B",
        "C+ vs C",
        "C vs B",
    }
    for name, comparison in report["comparisons"].items():
        after, before = (report["totals"][arm] for arm in name.split(" vs "))
        for key in ("v4", "strict", "endpoints"):
            assert comparison[key]["delta"] == after[key] - before[key]
        assert (
            comparison["network_v4_delta"] == after["network_v4"] - before["network_v4"]
        )
    assert report["comparisons"]["A+ vs C"]["v4"]["delta"] == 3


def test_endpoint_hit_can_coincide_with_lost_cpu_and_failed_ticket(marks):
    marks["FL04"]["C"] = drafts("FL04", ("对", "对"), ("没定", "-"))
    marks["FL04"]["A+"] = drafts("FL04", ("对", "错"), ("对", "对"))
    marks["FL03"]["C"] = drafts("FL03", ("错", "-"))
    marks["FL03"]["A+"] = drafts("FL03", ("对", "如实未定"))
    marks["FL02"]["A+"] = drafts("FL02", ("错", "-"))
    result = s.summarize(marks)["comparisons"]["A+ vs C"]
    ep = result["endpoints"]
    assert ep["delta"] == 1 and ep["gained"] == ["FL04", "FL03"]
    assert ep["from_unresolved"] == ["FL04"] and ep["from_wrong"] == ["FL03"]
    assert ep["lost"] == ep["to_wrong"] == ["FL02"]
    assert ep["pairs"]["FL04"] == ["没定", "对"]
    assert result["frontend_cpu_lost"]
    assert result["position_loss"] == [["FL02", "cartservice"]]
    assert result["mechanism_loss"] == [["FL04", "frontend"]]
    assert result["v4"]["rescue"] == ["FL03"] and result["v4"]["harm"] == ["FL02"]
    assert result["v4"]["delta"] == 0 and result["strict"]["delta"] == -1
    assert result["strict"]["rescue"] == []


def test_split_and_missing_change_stability_without_proving_a_flip(marks):
    marks["FL02"]["B+"][0][0] = None
    marks["FL03"]["B+"][0][0] = mark("FL03", ("没定", "-"))
    marks["FL04"]["C+"][1][0] = mark("FL04", ("没定", "-"), ("没定", "-"))
    marks["FL04"]["C+"][1][1] = None
    delta = s.summarize(marks)["comparisons"]["C+ vs B+"]
    for key in ("endpoints", "v4", "strict"):
        row = delta[key]
        assert row["gained"] == ["FL02", "FL03"] and row["lost"] == ["FL04"]
        assert row["missing"] == ["FL04", "FL02"] and row["split"] == ["FL03"]
    assert not delta["endpoints"]["from_unresolved"]
    assert not delta["v4"]["rescue"] and not delta["v4"]["harm"]
    assert delta["position_loss"] == [
        ["FL04", "frontend"],
        ["FL04", "productcatalogservice"],
    ]
    assert not delta["mechanism_loss"]


def test_control_extras_keep_slots_and_do_not_imply_endpoint_loss(marks):
    marks["FL09"]["C+"] = drafts("FL09", extra=True)
    marks["FL01"]["C+"][1] = [None, mark("FL01", extra=True)]
    report = s.summarize(marks)
    assert report["control_extras"]["FL01"]["C+"] == [[0, 0], [None, 1]]
    assert report["control_extras"]["FL09"]["C+"] == [[1, 1], [1, 1]]
    delta = report["comparisons"]["C+ vs C"]
    assert not delta["endpoints"]["lost"] and not delta["frontend_cpu_lost"]
    for key in ("v4", "strict"):
        assert delta[key]["controls_lost"] == ["FL09", "FL01"]
        assert delta[key]["harm"] == ["FL09"]


def test_missing_vote_alone_cannot_establish_cpu_regression(marks):
    marks["FL04"]["B+"][0][0] = None
    delta = s.summarize(marks)["comparisons"]["B+ vs B"]
    assert delta["frontend_cpu_stability_lost"] and not delta["frontend_cpu_lost"]
    assert delta["endpoints"]["lost"] == ["FL04"]
    assert not delta["endpoints"]["to_wrong"]


def test_all_missing_is_not_a_negative_grade(marks):
    for arms in marks.values():
        for arm in arms:
            arms[arm] = [[None, None], [None, None]]
    report = s.summarize(marks)
    assert sum(x["missing"] for x in report["totals"].values()) == 120
    for row in report["comparisons"].values():
        assert row["endpoints"]["missing"] == list(s.NETWORK)
        assert row["v4"]["missing"] == list(s.CASES)
        assert not row["v4"]["harm"] and not row["endpoints"]["lost"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.pop("FL02"),
        lambda m: m["FL03"].pop("A+"),
        lambda m: m["FL01"].update(original=[]),
        lambda m: m["FL09"]["B+"].pop(),
        lambda m: m["FL04"]["C+"][0].pop(),
        lambda m: m["FL04"]["A+"][0][1].update(success=False),
        lambda m: m["FL02"]["B"][1][1].update(causes=[["对", "-"]]),
    ],
)
def test_reject_incomplete_shapes_and_inconsistent_grades(marks, mutate):
    mutate(marks)
    with pytest.raises(ValueError):
        s.summarize(marks)
