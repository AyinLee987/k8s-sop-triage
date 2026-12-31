from collections import Counter

import pytest

from scripts import cue_withdrawal as t


def test_assignment():
    locked = t.verified()
    audit, replay = (locked["tasks"][name]["jobs"] for name in ("audit", "replay"))
    assert len(audit) == 24 and len(replay) == 160
    assert len(set(map(tuple, replay.values()))) == 160
    for rep in range(1, 7):
        group = [(k, a[0]) for k, a in replay.values() if a.endswith(str(rep))]
        assert len(group) == (48 if rep <= 2 else 16)
        for i in range(4):
            assert Counter(a for _, a in group[i::4]) == dict.fromkeys(
                t.ARMS, len(group) // 16
            )
    assert set(t.ACTIONS.values()) == {None, *t.ARMS}


def test_single_withdrawal_keeps_base_exactly():
    def paper(vote, start):
        return "header\n" + t.h.encode(
            {
                "候选": ["mail"],
                "追踪": [["mail", 5]],
                "补充": {
                    "接口票": {"mail": 1} if vote else None,
                    "未知票": 0 if vote else None,
                    "启动服务": "mail" if start else None,
                    "秒差": None,
                },
            }
        )

    a, b, s, c = (paper(i, j) for i, j in ((0, 0), (1, 0), (0, 1), (1, 1)))
    assert t.variants(a, b, c) == {"A": a, "B": b, "S": s, "C": c}
    for modified in (
        c.replace("header", "changed"),
        c.replace("5", "6"),
        c.replace('"秒差":null', '"秒差":0'),
    ):
        with pytest.raises(ValueError):
            t.variants(a, b, modified)
