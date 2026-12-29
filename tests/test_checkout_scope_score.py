import pytest

from scripts import checkout_scope_score as score

t = score.task


def toy():
    cases = t.material(t.slope.first.read(score.ROOT / t.slope.new.FILE.name))
    rows = {}
    for slot, (i, order, arm, menu) in t.design().items():
        pages = ["orders", "probes"] if arm == "base" else ["probes"]
        rows[slot] = {
            "calls": [[menu.index(p) + 1, True, k] for k, p in enumerate(pages, 1)],
            "answer": t.reference(cases[i]),
            "cost": [31, 15, 7],
            "values": [None] * 6,
            "issue": "",
            "extra": 0,
        }
    return rows


def test_two_policies():
    result = score.summarize(toy())
    for arm, n in (("base", 40), ("median", 20)):
        r = result["arms"][arm]
        assert r["ok"] == r["enough"] == 20
        assert r["control_errors"] == 0 and r["grade"] == {"correct": 60}
        assert r["queries"] == n and r["cost"]["cached"] == 300
    for group in result["paired"].values():
        assert group == {"both": list(range(2, 12)), "saved": [1] * 10}


def test_pairing_and_unsupported_control():
    rows = toy()
    for slot, (i, order, arm, menu) in t.design().items():
        if i == 6 and arm == "median":
            row = rows[slot]
            row["answer"][0] = "yes"
            row["calls"][0][0] = menu.index("X") + 1
        if i == 2 and arm == "base" and order == "AB":
            rows[slot]["calls"][0][1] = False
    result = score.summarize(rows)
    assert result["paired"]["BA"]["lost"] == [6]
    assert result["paired"]["AB"]["gain"] == [2]
    assert result["arms"]["median"]["control_errors"] == 2
    assert result["arms"]["median"]["grade"] == {
        "unsupported": 2,
        "wrong": 2,
        "correct": 56,
    }
    assert result["arms"]["base"]["loss"] == {"first": 1, "none": 19}


@pytest.mark.parametrize(
    "field,value",
    [
        ("extra", True),
        ("extra", 1),
        ("cost", [9, 9, 1]),
        ("cost", None),
        ("issue", "missing"),
        ("answer", ["yes", "no", "draft"]),
        ("calls", [[0, True, 1]]),
        ("calls", [[11, False, 1]]),
        ("calls", [[True, False, 1]]),
        ("calls", [[1, False, 2]]),
        ("body", "private"),
    ],
)
def test_projection_rejects_malformed(field, value):
    rows = toy()
    rows["01"][field] = value
    with pytest.raises(ValueError):
        score.summarize(rows)


def test_bind_proofs_and_collapse_simultaneous():
    h = t.h
    records = {}
    for k, (msg, pages) in t.entries().items():
        records[k] = {
            "prompt": h.digest(msg),
            "pages": h.digest(pages),
            "proof": {
                "issue": "timeout",
                "events": "1" * 64,
                "calls": [],
                "usage": {},
                "status": "timeout",
            },
            "answer": None,
        }
    for slot, batch, start in (("01", 2, 6), ("02", 4, 4), ("03", 6, 6)):
        records[slot]["proof"]["calls"] = [
            {"issued": 2, "ok": True, "start": 3, "end": 5, "batch": 2},
            {"issued": None, "ok": False, "start": start, "end": 7, "batch": batch},
        ]
    rows = score.project(records)
    assert rows["01"]["calls"] == rows["02"]["calls"] == [[2, True, 1], [0, False, 1]]
    assert rows["03"]["calls"][1] == [0, False, 2]
    assert score.summarize(rows)["arms"]["base"]["loss"] == {"missing": 20}
    records["01"]["pages"] = "2" * 64
    with pytest.raises(ValueError):
        score.project(records)


def test_incomplete_pair_neither_gain_nor_saving():
    rows = toy()
    rows["01"].update(issue="timeout", calls=[], answer=None, cost=None)
    result = score.summarize(rows)
    assert result["paired"]["BA"]["missing"] == [3]
    assert result["paired"]["BA"]["saved"] == [1] * 9
    assert "gain" not in result["paired"]["BA"]
    assert result["arms"]["median"]["queries"] == 20
    assert result["complete"]["median"]["queries"] == 19
    assert result["complete"]["base"]["queries"] == 38


def test_precision_and_adjacent_positions_do_not_change_a_decision():
    rows = toy()
    rows["20"]["values"] = score.numerals("8.814 8.612 0.202 195.269 421.109 225.840")
    result = score.summarize(rows)
    assert result["arms"]["base"]["ok"] == 20
    assert result["mismatch"] == {
        "20": [
            ["B", "before", "195.269", "195.179172", [[7, 8]]],
            ["B", "now", "421.109", "420.7336625", [[7, 8]]],
            ["B", "delta", "225.840", "225.5544905", True],
        ]
    }
    assert score.numerals("0.02 1.23") == [None, None, "0.02", None, None, "1.23"]
    with pytest.raises(ValueError):
        score.numerals("0.02")
    rows["20"]["values"][1] = "a"
    with pytest.raises(ValueError):
        score.summarize(rows)
