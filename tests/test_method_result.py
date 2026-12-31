import pytest

from scripts import method_result as r


def stats(bad, good):
    return {"removed_wrong": bad, "lost_correct": good}


@pytest.mark.parametrize(
    "bad,good,expected",
    [(0, 0, True), (2, 1, True), (2, 0, False), (3, 1, False), (3, 0, False)],
)
def test_strict_improvement_over_both_simple_controls(bad, good, expected):
    methods = {"same": stats(2, 0), "exists": stats(2, 4), "any": stats(bad, good)}
    assert r.qualifies({"methods": methods}) is expected
    methods["exists"] = stats(2, 0)
    assert not r.qualifies({"methods": methods})


def test_no_outside_win_from_repeated_uses_of_development_cases():
    obj = r.verified()
    assert not obj["advance"] and not obj["consider_change"]
    layers = obj["results"]
    assert layers["old"]["methods"]["any"] == layers["old"]["methods"]["same"]
    assert layers["old"]["methods"]["same"]["send"]["total"]["hits"] == 347
    assert layers["old"]["methods"]["same"]["send"]["unique"]["restored"] == 2
    assert layers["development"]["methods"]["same"]["send"]["unique"]["gain"] == 2
    assert layers["outside"]["methods"]["same"]["send"]["total"]["gain"] == 0
    assert layers["outside"]["pool"] == 4
    assert layers["new"]["n"] == 30 and layers["new"]["pool"] == 0
    assert layers["new"]["methods"]["same"]["send"] is None
