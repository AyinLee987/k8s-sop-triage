from scripts import joint_receipts as r


def test_direct_and_fallback_have_one_remaining_panel_id():
    plan = r.verified()
    assert plan["named"] == [3, 13, 14]
    assert plan["remaining"] == [111]
    assert plan["comparison"]["different_type"] == 1
    assert plan["omitted"]["K"] == [2, 12, 15]
    assert plan["details"]["14"]["markers"] == ["extra latency", "290ms", "duration"]
    for a, removed in plan["omitted"].items():
        assert plan["usable"][a] == [n for n in plan["usable"]["F"] if n not in removed]


def test_order_shuffles_all_five_in_each_repeat():
    vals = list(r.order().values())
    assert len(vals) == 40
    for i in range(8):
        one = vals[5 * i : 5 * i + 5]
        assert {code for _, code in one} == {a + str(i + 1) for a in r.ARMS}
    for offset in (0, 20):
        for j in range(5):
            assert len({x[0] for _, x in vals[offset + j : offset + 20 : 5]}) == 4


def test_name_in_tool_parameters_or_body_is_not_a_control():
    def item(i):
        return {"号": i, "工具": "logs", "回包": ["hello"], "状态": "returned"}

    rows = [item(i) for i in range(1, 16)]
    rows[0]["回包"] = [r.TARGET.upper()]
    rows[1]["参数"] = r.TARGET
    rows[3]["状态"] = "failed"
    m = r.control(rows, {5})
    assert set(m["eligible"]).isdisjoint({1, 2, 3, 4, 5, 13, 14})
    assert m["selected"] == [6, 12, 15] and m["distance"] == 5
    assert m["length_gap"] == 0
