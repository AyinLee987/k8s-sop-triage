from collections import Counter

import pytest

from scripts import rpc_handoff_eval as ev
from scripts import rpc_handoff_trial as t


@pytest.fixture(scope="module")
def cases():
    return t.materials()


def test_case_balance(cases):
    assert len(cases) == 38 and len({c["id"] for c in cases}) == 38
    assert Counter(c["method"] for c in cases) == dict.fromkeys(t.lab.METHODS, 19)
    for mode, n in Counter(c["mode"] for c in cases).items():
        assert n == (6 if "between" in t.lab.TRUTH[mode] else 2)


def test_first_page_and_position_are_blind_to_mode(cases):
    for c in cases:
        text = t.prompt(c["pages"][:1], [])
        assert all(
            label not in text for label in ('"mode"', c["id"], '"D":', '"N":', '"F":')
        )
        assert len(c["pages"][0]) == 3
        assert t.encode(c["pages"][1]) not in text
        assert t.encode(c["pages"][2]) not in text
        assert "stamps" not in t.prompt(c["pages"], [{}, {}])
    with pytest.raises(ValueError):
        t.prompt(cases[0]["pages"], [])


def test_boundaries_follow_visible_evidence(cases):
    expected = [
        Counter({"均不慢": 4, "待定": 34}),
        Counter({"待定": 24, "均不慢": 14}),
        Counter({"请求慢": 14, "响应慢": 4, "均不慢": 14, "待定": 6}),
    ]
    for i in range(3):
        refs = [ev.decision(c["pages"][: i + 1]) for c in cases]
        assert Counter(r["middle"] for r in refs) == expected[i]
        for c, r in zip(cases, refs, strict=True):
            if i == 0:
                assert not r["regions"] or r["regions"] == ["O"]
            else:
                assert [
                    t.lab.REGIONS[t.LOCATION.index(k)] for k in r["regions"]
                ] == list(t.lab.TRUTH[c["mode"]])


def test_anticipated_correct_guess_is_unearned_when_made(cases):
    c = next(x for x in cases if ev.decision(x["pages"])["middle"] == "请求慢")
    first, mid, last = [ev.decision(c["pages"][: i + 1]) for i in range(3)]
    assert "over_middle" in ev.compare(mid, last)
    assert ev.compare(last, mid) == ("miss_middle",)
    assert "over_region" in ev.compare(first, mid)
    assert "miss_region" in ev.compare(mid, first)
    assert ev.compare(mid, mid | {"next_check": "服务侧"}) == ()
    assert ev.compare(mid, None) == ("invalid",)


def test_preserve_two_regions_and_never_count_order_as_error(cases):
    ref = ev.decision(next(x for x in cases if x["mode"] == "double")["pages"])
    assert ref["regions"] == ["N-F", "F-D"]
    assert ev.compare(ref, ref | {"regions": ["F-D", "N-F"]}) == ()
    assert "miss_region" in ev.compare(ref, ref | {"regions": ["F-D"]})
    assert "duplicate" in ev.compare(ref, ref | {"regions": ["F-D", "F-D", "N-F"]})


def test_gray_intervals_do_not_become_positive_claims():
    assert ev.bucket(100) and ev.bucket(40) is False and ev.bucket(45) is None
    assert ev.decision([{"A": 50, "O": 1}])["area"] == "待定"
    with pytest.raises(ValueError):
        ev.decision([{"A": 1, "O": 10}])


def test_published_record_replays_against_prefix():
    import csv

    with ev.PUBLIC.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert ev.summarize(rows) == {
        1: {"miss_middle": 1, "exact": 37},
        2: {"exact": 38},
        3: {"exact": 38},
    }
    rows[-1]["middle"] = "均不慢"
    with pytest.raises(ValueError):
        ev.validate(rows)
