import json

import pytest

from scripts import split_receipts as s


def test_panels_preserve_text_and_only_remove_whole_numbered_receipts():
    rows = [{"号": i, "回包": ["x"]} for i in (1, 3, 11, 13, 15)]
    raw = "unchanged\n" + s.h.encode({"查询": rows, "附表": [{"号": 111}]})
    data = s.panels(raw)
    assert data["A"] == raw
    for k, ids in {"N": [1, 11, 15], "E": [1, 3, 11, 15], "L": [1, 11, 13, 15]}.items():
        head, rest = data[k].split("\n")
        info = json.loads(rest)
        assert head == "unchanged" and [a["号"] for a in info["查询"]] == ids
        assert info["附表"] == [{"号": 111}]
    with pytest.raises(ValueError):
        s.panels(raw.replace('"号":15', '"号":14'))


def test_sealed_opportunities_are_balanced_in_each_half():
    plan = s.verified()
    values = list(plan["jobs"]["all"].values())
    assert len(values) == 32 and len(set(plan["prompts"].values())) == 4
    for arm, expected in {"A": {3, 13}, "N": set(), "L": {13}, "E": {3}}.items():
        assert set(plan["usable"][arm]) & {3, 13, 14} == expected
        assert 111 in plan["usable"][arm]
    for h in (0, 16):
        for i in range(4):
            assert {name[0] for _, name in values[h + i : h + 16 : 4]} == set("ANEL")
