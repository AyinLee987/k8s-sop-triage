import pytest

from scripts import mail_factor as m


def test_controls_have_identical_legends_and_independent_numeric_channels():
    base = {"service": "svc", "container": "test"}
    probes = {
        "mode": "grpc",
        "success": 10,
        "failed": 0,
        "status": "ok",
        "成功中超过100ms次数": 4,
    }
    tcp = {m.TCP: {"healthy": [1, 2], "incident": [3, 4]}}
    g = {
        "说明": "legend",
        "offsets": [1, 2],
        "interval_s": 150,
        "rows": {"E01": {**base, **probes, **tcp}},
    }
    assert m.packet(g, "A") is None
    for arm, extra in (("B", {}), ("P", probes), ("T", tcp), ("G", {**probes, **tcp})):
        trial = m.packet(g, arm)
        assert trial["rows"]["E01"] == {**base, **extra}
        assert trial["说明"] == "legend"
        for key in ("offsets", "interval_s"):
            assert (key in trial) == (arm in ("P", "G"))
    assert m.packet(g, "G") == g
    with pytest.raises(ValueError):
        m.packet(g, "unknown")


def test_anchored_quotes_must_be_unique_and_intersect_the_reason_or_target():
    rows = ["body"] * 150
    rows[66] = "The mechanism is unknown."
    rows[128] = '  "object": "deployment/emailservice",'
    rows[129] = '  "why": "abcdefghijklmnop"'
    text = "\n".join(rows)
    assert m.location(text, "body")["lines"] is None
    assert m.location(text, "other")["lines"] is None
    assert not m.location(text, "")["exact"]
    assert m.location(text, rows[66]) == {
        "exact": False,
        "lines": [67, 67],
        "section": True,
    }
    assert m.location(text, "emailservice")["exact"]
    assert not m.location(text, "abcdefghijk")["exact"]
    assert m.location(text, "abcdefghijkl")["exact"]
    assert not m.location(text, '  "why": "abc')["exact"]
    assert m.location(text, rows[128] + "\n" + rows[129])["lines"] == [129, 130]


def test_simple_direction_requires_both_windows():
    pairs = {
        "healthy": {"a": {"fast": 10}, "b": {"fast": 9}, "c": {"fast": 10}},
        "incident": {"a": {"slow": 10}, "b": {"slow": 11}, "c": {"slow": 9}},
    }
    assert m.simple(pairs) == ["a"]


def test_public_plan_balances_two_blocks():
    plan = m.verified()
    assert set(plan["prompts"]) == set(m.ARMS)
    items = list(plan["order"].values())
    for i in (1, 2):
        assert sorted(items[(i - 1) * 5 : i * 5]) == sorted([arm, i] for arm in m.ARMS)
    assert len({x["digest"] for x in plan["prompts"].values()}) == 5
