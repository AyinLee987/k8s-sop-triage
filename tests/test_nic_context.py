"""The baseline stays byte-identical. Raw historical statuses constrain citations."""

from collections import Counter

import pytest

from scripts import nic_context as s


def test_identity_and_order():
    info, stage = s.setup()
    assert s.h.digest([info, stage.seal()]) == s.SIGN
    assert Counter(tuple(j) for j in stage.jobs.values()) == Counter(
        (k, a, i) for k in s.q.CASES for a in s.ARMS for i in (1, 2)
    )
    old = s.originals()
    counts = Counter()
    for j, (k, a, rep) in stage.jobs.items():
        assert stage.prompts[j].startswith(s.q.REQUEST)
        if a == "base":
            assert stage.prompts[j] == old[k]
        if a == "both" and rep == 1:
            v = info[k]
            extra = {p for p, _ in v["logs"]}
            errors = dict(v["unmeasured"])
            counts.update(errors.get(i, "body") for i in extra)
            assert set(v["base"]).isdisjoint(extra)
            assert [n for _, n in v["skills"]] == (
                [0, 1, 2] if k == "FL09-r1" else [0, 1]
            )
            assert "TodoWrite" not in stage.prompts[j]
    assert counts == Counter(body=57, no_data=24, error=1, error_args=1)


@pytest.mark.parametrize(
    "arm,expected",
    [("base", [3]), ("logs", [2, 3]), ("skills", [1, 3]), ("both", [1, 2, 3])],
)
def test_order(arm, expected):
    assert list(s.combine({3: "x"}, {2: "y"}, {1: "z"}, arm)) == expected
    with pytest.raises(ValueError):
        s.combine({3: "x"}, {3: "y"}, {1: "z"}, arm)


@pytest.mark.parametrize(
    "page,status,verified",
    [
        (1, "guide", False),
        (2, "unverified", False),
        (3, "header", False),
        (4, "unique", True),
        (5, "absent", False),
    ],
)
def test_guidance_and_empty_are_not_observations(page, status, verified):
    text = "EXTRA_LATENCY=290ms"
    shown = dict.fromkeys(range(1, 5), text)
    r = {
        "catalog": "app",
        "network": "possible",
        "frontend": "unknown",
        "why": "test",
        "evidence": [{"page": page, "quote": text}],
    }
    marks = s.parse(shown, {1: None, 2: None, 3: 1, 4: 0}, {2, 4}, {1}, r)
    assert marks["citations"] == [status]
    assert marks["verified_config"] is verified
