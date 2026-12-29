from collections import Counter

import pytest

from scripts import health_locator_eval as score
from scripts import health_locator_trial as trial


def test_balance_and_control():
    runs = trial.batch()
    assert sorted(i for i, *_ in runs) == list(range(1, 25))
    assert Counter(a for _, a, _ in runs) == {"A": 12, "B": 12}
    assert all({a, b} == set("AB") for _, a, b in runs)
    paper = {"10": "last", "2": "first"}
    x, y = (trial.prompt(paper, k) for k in trial.ARMS)
    assert y.replace(trial.CHECK, "") == x
    assert x.index("first") < x.index("last")
    with pytest.raises(ValueError):
        trial.prompt(paper, "Z")


def test_same_source_and_targets():
    labels = score.annotations()
    assert Counter(map(score.kind, labels.values())) == {
        "positive": 9,
        "negative": 13,
        "split": 2,
    }
    for pair in labels.values():
        if score.kind(pair) == "positive":
            assert pair[0]["turn"] == pair[1]["turn"]
            assert score.intersects(
                int(pair[0]["start"]), int(pair[0]["size"]), pair[1]
            )
    assert score.mentions(12, "PRODUCTCATALOG")
    assert not score.mentions(12, "frontend/checkout")
    assert score.mentions(17, "cartservice 资源")
    assert not score.mentions(5, "cartservice")


def test_overlap_edges():
    ref = {"size": "70", "start": "50"}
    assert score.intersects(34, 32, ref)
    assert not score.intersects(34, 31, ref)
    assert not score.intersects(105, 15, ref)
    assert score.intersects(85, 160, ref)
    assert not score.intersects(86, 160, ref)


SAMPLE = {
    "found": True,
    "target": "frontend",
    "quote": "claim",
    "turn": 2,
    "withdrawn": False,
    "next_step": "check",
    "action": "check",
    "context_turn": 1,
    "context_quote": "hello",
}


@pytest.mark.parametrize(
    "change",
    [
        {"turn": 1},
        {"action": "none"},
        {"context_quote": "false"},
        {"target": " "},
        {"next_step": ""},
        {"context_turn": 3},
    ],
)
def test_invalid_output(change):
    paper = {"1": "hello", "2": "my claim", "3": "hello"}
    assert score.validate_answer(paper, SAMPLE) == (3, True)
    assert not score.validate_answer(paper, {**SAMPLE, **change})[1]


def test_unique_and_abstention():
    assert not score.validate_answer({"1": "hello", "2": "claim claim"}, SAMPLE)[1]
    assert not score.validate_answer(
        {"1": "hello", "2": "x" * 241}, {**SAMPLE, "quote": "x" * 241}
    )[1]
    empty = {
        "found": False,
        "target": "",
        "quote": "",
        "turn": 0,
        "withdrawn": False,
        "next_step": "",
        "action": "none",
        "context_turn": 0,
        "context_quote": "",
    }
    assert score.validate_answer({}, empty) == (-1, True)
    assert not score.validate_answer({}, {**empty, "withdrawn": True})[1]
    with pytest.raises(ValueError):
        score.validate_answer({}, {**empty, "turn": False})


def simulation():
    labels = score.annotations()
    rows = []
    for i, a, b in trial.batch():
        ref = labels[i][0]
        for order, arm in enumerate((a, b), 1):
            positive = score.kind(labels[i]) == "positive"
            selected = positive and (arm == "B" or i not in (4, 7))
            rows.append(
                {
                    "id": i,
                    "arm": arm,
                    "order": order,
                    "found": int(selected),
                    "group": score.kind(labels[i]),
                    "valid": 1,
                    "turn": int(ref["turn"]) if selected else 0,
                    "start": int(ref["start"]) if selected else -1,
                    "size": int(ref["size"]) if selected else 0,
                    "same_target": int(selected),
                    "withdrawn": 0,
                    "action": "check" if selected else "none",
                    "seconds": 1,
                    "tokens": 12,
                    "cached": 5,
                }
            )
    return rows


def test_regressions():
    rows = simulation()
    result = score.summarize(rows)
    assert result["gain"] == 2 and not result["loss"] and result["quantitative_gate"]
    with pytest.raises(ValueError):
        score.summarize(rows[:-1])
    with pytest.raises(ValueError):
        score.summarize([*rows, rows[0]])
    known = next(x for x in rows if x["arm"] == "B" and x["id"] == 12)
    known["action"] = "diagnose"
    assert not score.summarize(rows)["quantitative_gate"]
    known["action"] = "check"
    known["turn"] -= 1
    assert score.summarize(rows)["B"]["positive_earlier"] == 1
    known["turn"] += 1
    known["same_target"] = 0
    assert score.summarize(rows)["B"]["positive_other_target"] == 1


def test_no_trade_for_extra_alerts():
    rows = simulation()
    neg = next(x for x in rows if x["arm"] == "B" and x["group"] == "negative")
    neg.update(turn=1, found=1, action="keep", size=25, start=0)
    result = score.summarize(rows)
    assert result["B"]["negative_alerts"] == 1 and not result["quantitative_gate"]
