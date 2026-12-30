"""Grade and quote checks fail independently. Readers never see a worker ID or arm."""

from collections import Counter

from scripts import nic_workorder_grade as g


def fake():
    case = "FL04"
    v4 = {
        "causes": [
            {
                "target": x["object"]["name"],
                "position": "对",
                "mechanism": "对",
                "quote": "sample",
                "why": "sample",
            }
            for x in g.grade._truth(case)
        ],
        "extras": [],
        "note": "",
    }
    return case, {
        "v4": v4,
        "scope": {"stance": "endpoint", "statement": "one assertion"},
    }


def test_missing_and_duplicate():
    case, raw = fake()
    for text in ("not here", "one assertion one assertion"):
        row = g.inspect(case, text, raw)
        assert row["v4"]["success"] and row["scope"] == ["unverified"]
    raw["v4"]["causes"].reverse()
    assert g.inspect(case, "xone assertion", raw) == {
        "scope": ["endpoint", 1, 13],
        "v4": None,
    }


def test_twice_without_anchors():
    items = {"001": "some report", "021": "another report"}
    stage = g.prepare(items)
    assert stage.model == "gpt-6.3-astra"
    assert Counter(tuple(v) for v in stage.jobs.values()) == Counter(
        (k, n) for k in items for n in [1, 2]
    )
    for j, (k, _) in stage.jobs.items():
        msg = stage.prompts[j]
        assert items[k] in msg
        assert "FL04-r" not in msg and "FL09-r" not in msg
        assert g.w.CUE not in msg


def test_blind_instructions_and_design_are_fixed():
    stage = g.prepare({k: "anonymous" for k in g.w.design()})
    assert (
        g.h.digest(stage.seal())
        == "98bf50ed3467ef82a18b9e6786163247a5a33b7fb459824ce760b08f257a68f4"
    )
