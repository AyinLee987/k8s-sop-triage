import pytest

from scripts import cfs_member_scores as g

HI = ("高", "低")
UNK = ("未定", "未定")


def build(
    first=1, quote="业务=高", prefix="", reason="可复核", states=(HI, UNK, HI, HI)
):
    notes = [
        f"{prefix}业务={a}；边车={b}；补查={g.m.action((a, b))}；依据={reason}"
        for a, b in states
    ]
    return g.m.decode(
        [
            *({"note": t} for t in notes[:3]),
            {"first": first, "quote": quote, "reason": "复核", "final": notes[-1]},
        ]
    )


@pytest.mark.parametrize(
    "kwargs,located",
    [
        ({}, True),
        ({"prefix": "  ", "quote": "边车=低"}, True),
        ({"first": 2}, False),
        ({"reason": "业务=高"}, False),
        ({"quote": "业务"}, False),
        ({"quote": "可复核"}, False),
        ({"quote": "边车=低；补查=无需"}, True),
        ({"quote": "业务=低"}, False),
        ({"quote": "业务=高；边车=低", "first": 2, "states": (UNK, HI, HI, HI)}, True),
    ],
)
def test_earliest_localization_not_a_reason_match(kwargs, located):
    assert g.attribution(build(**kwargs))[3] == located


def test_known_later_does_not_excuse_earlier():
    r = dict(zip(g.HEAD[16:], g.measure(build(), HI, HI), strict=True))
    assert r["first"] == 1 and r["located"] == 1
    assert r["unsupported_hits"] == r["lucky"] == 2
    assert r["d3_correct"] == r["d3_next"] == 1
    assert r["third_resolved"] == 2
    a = dict(zip(g.HEAD[16:], g.measure(build(), UNK, HI), strict=True))
    assert a["third_unsupported"] == 2 and a["third_resolved"] == 0
    assert a["d3_correct"] == a["d3_next"] == 0


def test_unknown_protection_and_actions_are_independent():
    actual = ("低", "未定")
    result = build(0, "", states=(UNK, UNK, ("低", "低"), actual))
    r = dict(zip(g.HEAD[16:], g.measure(result, actual, actual), strict=True))
    assert r["abstained"] == r["final_correct"] == r["final_next"] == 1
    assert r["small_upgrades"] == r["third_unsupported"] == 1
    assert r["third_mistakes"] == 0 and r["third_resolved"] == 1


def test_verify_published_worlds_and_stopping():
    data = g.m.data()
    jobs = g.m.design()
    results = {
        k: (
            build(0, "", states=(UNK,) * 4),
            {"events": "test", "status": 0, "usage": {}},
        )
        for k in list(jobs)[:16]
    }
    rows = list(g.rows(results, data))
    assert len(rows) == 17
    for r in rows[1:]:
        assert len(r) == len(g.HEAD)
        assert r[12] in (3, 5) and r[15] == ("??" if r[4] == "A" else r[14])
    assert g.defaults([0, 111], 50) == (1, ("低", "低"))
    results["01"] = (build(), results["01"][1])
    with pytest.raises(ValueError, match="stopping"):
        list(g.rows(results, data))
