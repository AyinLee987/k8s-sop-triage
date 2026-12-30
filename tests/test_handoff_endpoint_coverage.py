"""Do not count a range limit, or an exact return alone, as a testable endpoint."""

from collections import Counter

from scripts import handoff_endpoint_coverage as c


def test_required_inputs_and_all_four_checks():
    last = {"kind": "last", "digits": 3}
    agree = dict.fromkeys(range(4), True)
    assert c.eligible(last, [1], agree)
    assert not c.eligible(last, [], agree)
    assert not c.eligible(last, [2], agree | {0: False})
    assert not c.eligible(last, [1], {})
    assert not c.eligible(last | {"digits": 1}, [2], agree)
    for other in ("range", "about", "missing"):
        assert not c.eligible(last | {"kind": other}, [2], agree)


def test_natural_coverage():
    data = c.check()
    assert len(data["scenes"]) == 6
    assert all(all(v["agree"].values()) for v in data["scenes"].values())
    table = data["table"]
    assert len(table) == 16 and all(v["delivery"] for v in table.values())
    other = [v for k, v in table.items() if not k.startswith("233FV08")]
    assert Counter(v["kind"] for v in other) == {"range": 8, "about": 4, "missing": 1}
    assert sum(v.get("digits") == 3 for v in other) == 5
    assert all("decision" not in v for v in other)
    assert table["233FV08B"]["decision"] == "conflict"
    assert table["233FV08B"]["alternate"]["counts"] == [515, 515]
    assert table["233FV08A"]["decision"] == "possible"
    assert "decision" not in table["233FV08C"]
