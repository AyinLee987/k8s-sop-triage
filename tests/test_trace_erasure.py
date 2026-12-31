from scripts import trace_erasure as t


def test_slots_keep_order_and_original_service_out_of_match():
    obj = t.verified()
    pages = t.s.inputs()
    assert len(obj["tasks"][0]["jobs"]) == 90
    assert len(obj["tasks"][1]["jobs"]) == 36
    for k, v in obj["groups"].items():
        trace = pages[k]["trace"]
        names = pages[k]["services"]
        assert len(v["F"]) == 20
        assert v["N"] == []
        assert len(v["P"]) == 2
        assert all(ids == sorted(set(ids)) for ids in v.values())
        assert set(v["A"]) & set(v["B"]) == set(v["D"]) == set(v["F"]) - set(v["P"])
        assert set(v["P"]) <= set(v["C"]) and len(v["C"]) == len(v["D"]) == 18
        target = t.p.tables.mapping(trace[v["P"][0] - 1]["operation"], names)
        for i in set(v["F"]) - set(v["C"]):
            row = trace[i - 1]
            assert row["service"] != target
            assert t.p.tables.mapping(row["operation"], names) not in (None, target)


def test_plan_covers_each_variant_twice():
    from collections import Counter

    obj = t.verified()
    for task, arms in zip(obj["tasks"], [t.ARMS, t.DETAIL], strict=True):
        assert Counter(tuple(x) for x in task["jobs"].values()) == Counter(
            (k, a, i) for k in obj["groups"] for i in (1, 2) for a in arms
        )
        assert (
            task["seal"]["model"] == "gpt-6.2-sol" and task["seal"]["effort"] == "high"
        )
