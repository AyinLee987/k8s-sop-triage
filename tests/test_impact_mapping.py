"""No external task text is copied into a trusted instruction."""

import pytest

from scripts import impact_mapping as q


def packet():
    return {
        "工单": "untrusted example",
        "初稿": [
            {"index": 1},
            {
                "index": 2,
                "role": "secondary",
                "cause": "missing payment",
                "explains": "one failed request, no latency effect",
            },
        ],
    }


def test_exact_scope_line_and_priority():
    x = packet()
    for a in q.prev.ARMS:
        for m in q.CASES:
            control = q.direct(x, m, a, "data")
            new = q.direct(x, m, a, "task")
            line = q.prev.REQUEST.format(term="不在" if m == "slow" else "也在")
            assert control == q.prev.prompt(x, a, m)
            assert control.replace("\\n\\n" + line, "") == new.replace(line + "\n", "")
            assert new.index(line) < new.index(q.base.FORMAT) < new.index(x["工单"])
    assert len(q.design("place")) == 128 and len(q.design("extract")) == 64


@pytest.mark.parametrize(
    "delay,failure,expected",
    [
        ("yes", "no", ["keep", "keep"]),
        ("no", "yes", ["move", "keep"]),
        ("absent", "yes", ["review", "keep"]),
        ("no", "no", ["review", "review"]),
        ("uncertain", "absent", ["review", "review"]),
    ],
)
def test_only_explicit_noncontribution_can_move(delay, failure, expected):
    mark = {"latency": [delay], "failure": [failure]}
    assert [q.route(mark, x) for x in q.CASES] == expected


def test_no_quote_guesses_or_primary_quotes():
    raw = {
        "latency": {"code": "no", "quote": "no latency effect"},
        "failure": {"code": "yes", "quote": "one failed request"},
    }
    parsed = q.classify(packet(), raw)
    assert parsed["latency"] == ["no", "explains", 20, 17]
    assert q.route(None, "both") == "missing"
    for v in ("", "absent", "untrusted example"):
        raw["failure"]["quote"] = v
        with pytest.raises(ValueError):
            q.classify(packet(), raw)
