from collections import Counter

from scripts import ping_menu as m


def test_groups():
    lock = m.verified()
    plan = m.t.prior.verified()
    rows = lock["jobs"]
    assert len(rows) == 16
    assert len({tuple(r["cell"]) for r in rows}) == 16
    assert Counter(Counter(r["prompt"] for r in rows).values()) == {2: 8}
    for i, row in enumerate(rows):
        k, direct, pos, r = row["cell"]
        prompt, cfg, _ = m.t.make(m.view(plan, row["cell"]), row["job"])
        assert "公开进度消息" not in prompt
        assert r == str(i // 8 + 1)
        assert list(cfg)[pos - 1] == direct
        assert cfg[direct] == {
            "route": m.t.prior.LABEL["direct"],
            "ms": plan["items"][k]["direct"],
        }
        assert (
            prompt.split("可调取")[0]
            == m.t.make(plan, row["job"])[0].split("可调取")[0]
        )
