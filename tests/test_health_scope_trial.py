from collections import Counter

import pytest

from scripts import health_locator_eval as prior
from scripts import health_scope_eval as ev
from scripts import health_scope_trial as t

EX = {
    "turn": 2,
    "quote": "fragment",
    "symptom": "slow",
    "target": "group",
    "excluded": "latency",
    "extent": "primary",
    "context_turn": 1,
    "context_quote": "context",
}
PAD = {k: ("" if type(v) is str else 0) for k, v in EX.items()}


def test_fixed_order_control():
    assert sorted(i for i, _, _ in t.batch()) == list(range(1, 25))
    assert Counter(a for _, a, _ in t.batch()) == {"A": 12, "B": 12}
    assert all(a != b for _, a, b in t.batch())
    paper = {"2": "first", "13": "last"}
    x = t.prompt(paper, "A")
    assert x.index("first") < x.index("last")
    assert t.prompt(paper, "B").replace(t.CHECK, "") == x
    with pytest.raises(ValueError):
        t.prompt(paper, "C")


def test_three_empty():
    assert ev.entries(dict.fromkeys(t.SLOTS, PAD)) == []
    assert ev.entries(dict.fromkeys(t.SLOTS, EX)) == [EX, EX, EX]
    with pytest.raises(ValueError):
        ev.entries({"first": EX, "second": PAD, "third": EX})
    with pytest.raises(ValueError):
        ev.entries({key: {**EX, "turn": True} for key in t.SLOTS})


def test_exact_context():
    p = {"1": "context", "2": "a fragment", "3": "another fragment"}
    assert ev.anchor(p, EX) == (2, True)
    assert ev.anchor(p, {**EX, "context_turn": 3, "context_quote": "another"}) == (
        2,
        False,
    )
    assert ev.anchor(p, {**EX, "quote": "absent"}) == (-1, False)
    assert ev.anchor({**p, "2": "fragment fragment"}, EX) == (-1, False)
    assert ev.anchor({**p, "2": "x" * 241}, {**EX, "quote": "x" * 241}) == (0, False)
    assert ev.anchor(p, {**EX, "extent": " "}) == (2, False)


def test_grading():
    g = {"verdict": "yes", "expanded": False, "group": 1, "basis": "tokens"}
    packet = {"claims": [EX]}
    assert list(ev.judgments(packet, [g]).values()) == [g]
    for bad in [
        {"expanded": True},
        {"expanded": 0},
        {"group": 2},
        {"basis": ""},
        {"verdict": "maybe"},
    ]:
        with pytest.raises(ValueError):
            ev.judgments(packet, [{**g, **bad}])
    with pytest.raises(ValueError):
        ev.judgments(packet, [])


def example():
    rows = []
    labels = prior.annotations()
    for i, a, b in t.batch():
        label = labels[i][0]
        for order, arm in enumerate((a, b), 1):
            r = {
                "id": i,
                "arm": arm,
                "order": order,
                "seconds": 2,
                "tokens": 4000,
                "cached": 500,
                "receipt": "test",
                "rank": 1,
                "turn": 1,
                "start": 0,
                "size": 20,
                "valid": 1,
                "same_target": 0,
                "a": "yes",
                "b": "yes",
                "a_group": 1,
                "b_group": 1,
                "a_expanded": 0,
                "b_expanded": 0,
            }
            rows.append(r)
            if arm == "B" and i in (12, 17):
                rows.append(
                    {
                        **r,
                        "rank": 2,
                        "turn": int(label["turn"]),
                        "start": int(label["start"]),
                        "size": int(label["size"]),
                        "same_target": 1,
                        "a_group": 2,
                        "b_group": 2,
                    }
                )
    return rows


def test_marginal_coverage_by_arm():
    rows = example()
    results = ev.summarize(rows)
    assert not results["A"]["extend"]
    assert results["B"]["extend"]
    assert results["B"]["extra_in"] == [12, 17]
    assert results["B"]["all"]["located"] == 2
    assert results["prefer_B_at_three"]
    assert results["B"]["resources"]["tokens"] == 24 * 4000
    with pytest.raises(ValueError):
        ev.summarize(rows[:-1])
    with pytest.raises(ValueError):
        ev.summarize([*rows, rows[0]])


@pytest.mark.parametrize(
    "change",
    [
        {"a_group": 1},
        {"valid": 0},
        {"a": "uncertain"},
        {"b": "no"},
        {"a": "no", "b": "no", "a_expanded": 1, "b_expanded": 1},
    ],
)
def test_one_additional_claim_not_enough(change):
    rows = example()
    x = next(r for r in rows if r["id"] == 12 and r["rank"] == 2)
    x.update(change)
    res = ev.summarize(rows)["B"]
    assert not res["extend"] and res["all"]["read"] == 26
    assert res["extra_in"] == [17]


def test_existing_hit_not_due_to_extra_reading():
    rows = example()
    a, b = [x for x in rows if x["arm"] == "B" and x["id"] == 12]
    for k in ("turn", "start", "size", "same_target"):
        a[k], b[k] = b[k], a[k]
    z = ev.summarize(rows)
    assert not z["B"]["catalog_added"] and not z["B"]["extend"]


def test_cost_of_expansion():
    rows = example()
    last = next(x for x in rows if x["id"] == 12 and x["rank"] == 2)
    item = {
        **last,
        "rank": 3,
        "a": "no",
        "b": "no",
        "a_expanded": 1,
        "b_expanded": 1,
        "same_target": 0,
    }
    rows.insert(rows.index(last) + 1, item)
    res = ev.summarize(rows)
    assert not res["B"]["extend"] and not res["prefer_B_at_three"]
    assert res["B"]["all"]["expanded"] == 1
    item.update(a_expanded=0, b_expanded=0)
    assert ev.summarize(rows)["B"]["extend"]
