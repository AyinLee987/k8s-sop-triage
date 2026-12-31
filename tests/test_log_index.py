import pytest

from scripts import log_index as a


def test_preserve_query_metadata_and_neighbours():
    rows = [
        {
            "号": i,
            "状态": "returned",
            "工具": "logs",
            "参数": "logs s",
            "回包": [str(i)],
        }
        for i in range(1, 5)
    ]
    new = a.masked(rows, 2)
    assert rows[1]["回包"] == ["2"]
    assert new == [rows[0], {**rows[1], "回包": [a.MARK]}, *rows[2:]]
    rows[1]["状态"] = "failed"
    with pytest.raises(ValueError):
        a.masked(rows, 2)


def test_balanced_slots_and_one_policy_sentence():
    plan = a.verified()
    for group in plan["jobs"].values():
        codes = [s[:-1] for _, s in group.values()]
        assert len(codes) == 16
        for i in range(4):
            assert len(set(codes[i::4])) == 4
    for v in "FDIM":
        assert plan["sizes"][v + "Z"] == plan["sizes"][v + "R"] + len(a.OPTION)
        assert 0 not in plan["usable"][v + "R"]
        assert plan["usable"][v + "R"] + [0] == plan["usable"][v + "Z"]
        assert (13 in plan["usable"][v + "R"]) == (v != "D")


def test_zero_only_valid_on_optional_and_never_cover_missing_page():
    allowed = a.verified()["usable"]
    for arm in allowed:
        for n in (0, 13):
            raw = {"suspects": [{"service": "currencyservice", "ref": n}]}
            if n in allowed[arm]:
                assert a.p.intake.mark(raw, allowed[arm])["refs"] == {
                    "currencyservice": n
                }
            else:
                with pytest.raises(ValueError):
                    a.p.intake.mark(raw, allowed[arm])
