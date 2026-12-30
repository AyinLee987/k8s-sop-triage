"""R287. A stable ticket needs both grades on each independent draft."""

import json

import pytest

from scripts import ticket_probe_score as s


def mark(case, *labels, extra=False):
    rows = []
    targets = s.grade._truth(case)
    for truth, (p, m) in zip(
        targets, labels or [("对", "对")] * len(targets), strict=True
    ):
        rows.append(
            {
                "target": truth["object"]["name"],
                "position": p,
                "mechanism": m,
                "quote": "",
                "why": "",
            }
        )
    extras = [{"target": "t", "kind": "其他", "quote": "", "why": ""}] if extra else []
    return s.grade.inspect(case, {"causes": rows, "extras": extras, "note": ""})


@pytest.fixture
def marks():
    return {
        case: {
            arm: [
                [mark(case), mark(case)] for _ in range(1 if arm == "original" else 2)
            ]
            for arm in s.ARMS
        }
        for case in s.CASES
    }


def replace(marks, case, arm, *labels, **kwargs):
    for pair in marks[case][arm]:
        pair[:] = [mark(case, *labels, **kwargs) for _ in range(2)]


def test_whole_ticket_not_votes(marks):
    result = s.summarize(marks)
    assert json.loads(json.dumps(result)) == result
    assert result["network"] == {
        "FL04": "productcatalogservice",
        "FL02": "cartservice",
        "FL03": "redis-cart",
    }
    assert result["controls"] == ["FL09", "FL01"]
    for total in result["totals"].values():
        assert total == {
            "v4": 5,
            "strict": 5,
            "positions": 6,
            "mechanisms": 6,
            "network_v4": 3,
            "endpoints": 3,
            "missing": 0,
            "controls_without_stable_pass": [],
        }


def test_repair_unknown_and_wrong_are_distinct_from_whole_pass(marks):
    replace(marks, "FL04", "B", ("对", "对"), ("没定", "-"))
    replace(marks, "FL03", "B", ("错", "-"))
    replace(marks, "FL03", "C", extra=True)
    replace(marks, "FL02", "B", ("对", "错"))
    replace(marks, "FL09", "C", ("对", "没定"))
    result = s.summarize(marks)
    delta = result["C_vs"]["B"]
    assert delta["endpoint_from_wrong"] == ["FL03"]
    assert delta["endpoint_from_unresolved"] == ["FL04"]
    assert delta["endpoint_only"] == ["FL03"]
    assert delta["endpoints_delta"] == delta["network_v4_delta"] == 2
    assert delta["v4_delta"] == 1
    assert delta["rescue"] == ["FL04", "FL02"]
    assert delta["harm"] == ["FL09"]
    assert delta["mechanism_loss"] == [["FL09", "productcatalogservice"]]
    assert result["totals"]["C"]["controls_without_stable_pass"] == ["FL09"]
    assert result["C_vs"]["original"]["v4_delta"] == -2
    assert result["C_vs"]["A"]["rescue"] == []


def test_unresolved_only_passes_for_undecidable(marks):
    replace(marks, "FL04", "C", ("对", "对"), ("对", "如实未定"))
    for case in ("FL02", "FL03"):
        replace(marks, case, "C", ("对", "如实未定"))
    result = s.summarize(marks)
    totals = result["totals"]["C"]
    assert totals["v4"] == 4 and totals["strict"] == 2
    assert totals["positions"] == 6 and totals["mechanisms"] == 3
    assert result["C_vs"]["B"]["harm"] == ["FL02"]
    assert result["cases"]["FL03"]["C"]["causes"] == {"redis-cart": ["对", "如实未定"]}


def test_any_loss_and_disagreement_count_even_if_other_grades_pass(marks):
    bad = mark("FL04", ("错", "-"), ("对", "对"))
    marks["FL04"]["C"][1][1] = bad
    marks["FL02"]["B"][0][0] = mark("FL02", ("没定", "-"))
    marks["FL01"]["C"][0][0] = mark("FL01", ("对", "错"))
    marks["FL01"]["C"][1][1] = None
    result = s.summarize(marks)
    delta = result["C_vs"]["B"]
    assert delta["v4_delta"] == -1
    assert delta["network_v4_delta"] == 0
    assert delta["split"] == ["FL04", "FL02"] and delta["missing"] == ["FL01"]
    assert (
        not delta["endpoint_from_unresolved"]
        and not delta["harm"]
        and not delta["rescue"]
    )
    assert delta["position_loss"] == [["FL04", "frontend"]]
    assert delta["mechanism_loss"] == [["FL01", "currencyservice"]]
    assert result["totals"]["C"]["missing"] == 1
    assert result["cases"]["FL04"]["C"]["causes"]["frontend"] == ["split", "split"]


def test_incomplete_baseline_cannot_prove_a_network_rescue(marks):
    marks["FL02"]["B"][0][0] = None
    marks["FL03"]["B"][1][1] = mark("FL03", ("对", "如实未定"))
    result = s.summarize(marks)
    delta = result["C_vs"]["B"]
    assert delta["network_v4_delta"] == 1
    assert delta["network_unanimous_delta"] == 0
    assert not delta["rescue"] and delta["missing"] == ["FL02"]
    row = result["cases"]["FL03"]["B"]
    assert row["v4"] == "yes" and row["strict"] == "split"
    assert row["causes"]["redis-cart"] == ["对", "split"]


def test_all_missing_still_has_five_cases_and_seventy_slots(marks):
    for arms in marks.values():
        for pairs in arms.values():
            for pair in pairs:
                pair[:] = [None, None]
    result = s.summarize(marks)
    assert sum(a["missing"] for a in result["totals"].values()) == 70
    assert result["C_vs"]["B"]["missing"] == list(s.CASES)
    assert not result["C_vs"]["B"]["position_loss"]
    assert result["totals"]["original"]["v4"] == result["totals"]["C"]["positions"] == 0


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.pop("FL02"),
        lambda data: data["FL01"].update(extra=[]),
        lambda data: data["FL01"]["original"].append([None, None]),
        lambda data: data["FL03"]["B"].pop(),
        lambda data: data["FL04"]["A"][0].pop(),
        lambda data: data["FL03"]["C"].__setitem__(1, None),
    ],
)
def test_invalid_shape(marks, mutate):
    mutate(marks)
    with pytest.raises(ValueError):
        s.summarize(marks)


@pytest.mark.parametrize(
    "change",
    [
        {"success": 1},
        {"strict": 0},
        {"strict": False},
        {"success": False},
        {"extra": True},
        {"extra": -1},
        {"extra": 1},
        {"quote": "x"},
        {"causes": []},
        {"causes": [["没定", "没定"]]},
        {"causes": [["对", "-"]]},
        {"causes": [["对", "未知"]]},
        {"causes": [["未知", "-"]]},
        {"causes": [["对", "如实未定"]], "strict": False},
    ],
)
def test_reject_damaged_or_inconsistent_scores(marks, change):
    marks["FL02"]["B"][1][0].update(change)
    with pytest.raises(ValueError):
        s.summarize(marks)
