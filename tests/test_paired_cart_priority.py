import json

import pytest

from scripts import paired_cart_priority as score


def test_inclusive_latency_eligibility_and_exact_ratio():
    assert score.paired([(440, 180)] * 2) == "basket"
    assert score.paired([(441, 180)] * 2) == "directory"
    assert score.paired([(441, 179), (441, 180)]) is None
    assert score.paired([(441, 180)]) is None
    assert score.paired([]) is None
    assert score.paired([(900, 0), (900, 400)], True) is None


def test_stability_checks_n_and_change_of_result():
    assert score.stable([(441, 180)] * 2) is None
    assert score.stable([(441, 180)] * 3) == "directory"
    assert score.stable([(441, 180)] * 2 + [(0, 180)]) is None
    assert score.stable([(100, 180)] * 2 + [(100, 179)]) is None


def test_conflict_never_votes_and_unknown_is_its_own_sensitivity():
    pairs = [
        [1, 3, 2, 5, 500, 200, k, False]
        for k in ("same", "same", "unknown", "conflict")
    ]
    r = {"pairs": pairs, "P": [5, 200], "A": [5, 400]}
    assert score.policy(r) == {
        "stable": "directory",
        "paired": "directory",
        "same": "directory",
        "individual": "directory",
        "independent": "basket",
    }
    pairs.pop(0)
    result = score.policy(r)
    assert result["stable"] is None and result["same"] is None


@pytest.mark.parametrize(
    ("products", "expect"),
    [
        (["ABCDEFGHI1"], "same"),
        ([], "unknown"),
        (["ABCDEFGHI2"], "conflict"),
        (["ABCDEFGHI1", "ABCDEFGHI1"], "conflict"),
        ([None], "conflict"),
    ],
)
def test_sku_marker(products, expect):
    post = {
        "http.req.id": "b",
        "session": "u",
        "http.req.path": "/cart",
        "http.req.method": "POST",
    }
    lines = [
        {"http.req.path": "/product/ABCDEFGHI1"},
        post,
        *[{**post, "message": "adding to cart", "product": p} for p in products],
        post,
    ]
    seq = {"product": [0, 1], "post": [2, len(lines)]}
    assert score.marker([json.dumps(x) for x in lines], "frontend", seq) == expect


def test_frozen_summary():
    rows = json.loads(score.LEDGER.read_text(encoding="utf-8"))
    metrics = score.evaluate(rows)["totals"]
    assert metrics["stable"] == [6, 0, 5, 0]
    assert metrics["paired"] == metrics["same"] == metrics["individual"] == [8, 0, 3, 0]
    assert metrics["independent"] == [10, 0, 1, 0]
    pairs = [p for r in rows if r["slow"] for p in r["pairs"]]
    assert len(pairs) == 34
    assert sum(p[6] == "same" for p in pairs) == 33


@pytest.mark.parametrize("field", ["pairs", "A", "P", "slow", "abstain"])
def test_changed_ledger_rejected(field):
    rows = json.loads(score.LEDGER.read_text(encoding="utf-8"))
    r = rows[0]
    if field == "pairs":
        r["pairs"].append(r["pairs"][0])
    elif field == "slow":
        r[field] += 1
    elif field == "abstain":
        r[field] = True
    else:
        r[field][0] += 1
    with pytest.raises(ValueError):
        score.evaluate(rows)
