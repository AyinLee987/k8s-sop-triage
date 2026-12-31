from collections import Counter

from scripts import ping_handoff as t


def test_lock_and_controls():
    plan = t.prior.verified()
    jobs = [r["job"] for r in t.verified()["jobs"]]
    assert len(set(map(tuple, jobs))) == 48
    assert Counter(k for k, _, _ in jobs[:6]) == {"5": 3, "21": 3}
    for k, rep, arm in jobs:
        text, cfg, tag = t.make(plan, [k, rep, arm])
        assert (tag in text) == (arm != "A")
        assert "不调用工具" not in text and "slow" not in text
        assert cfg["X"] == t.make(plan, [k, str(3 - int(rep)), "A"])[1]["Y"]
        for key in ("A", "B", "C"):
            assert cfg == t.make(plan, [k, rep, key])[1]


def test_public_fields_only():
    val = {"check": "redis", "confirmed": "unknown", "excluded": "cart"}
    valid = t.h.encode(dict(id="x", **val))
    assert t.parse(valid, "x", "C") == val
    assert t.parse(valid, "y", "C") is None
    assert t.parse(valid, "x", "B") is None
    assert t.parse(valid, "x", "A") is None
    assert t.parse('{"id":"x","id":"x"}', "x", "B") is None
    assert t.parse('{"id":"x"}', "x", "B") == {"matched": True}
    assert t.parse('{"id":"x"}', "x", "C") is None
    assert t.parse("\n" + valid + "\n", "x", "C") == val
    assert t.parse(t.h.encode(dict(evidence="ok", **val))) == val
    assert t.parse(t.h.encode(dict(evidence="", **val))) is None
    assert t.parse(t.h.encode(dict(val, confirmed="possible", evidence="ok"))) is None


def test_event_privacy():
    def wrap(item):
        return t.event({"type": "item.completed", "item": item}, 10, "x", "B")

    assert wrap({"type": "reasoning", "text": "private"}) is None
    assert wrap({"type": "agent_message", "phase": "commentary", "text": "prose"}) == [
        "note",
        10,
        None,
    ]
    assert wrap(
        {
            "type": "mcp_tool_call",
            "server": "oncall",
            "tool": "inspect",
            "arguments": {"page": "X"},
            "result": {"content": [{"type": "text", "text": "ok"}]},
        }
    ) == ["done", 10, "X", t.h.digest("ok")]
    assert wrap(
        {"type": "mcp_tool_call", "server": "oncall", "tool": "inspect", "error": True}
    ) == ["failed_call", 10]
    assert wrap({"type": "command_execution"}) == ["other", 10]
