"""Synthetic checks of the crossed prompt and ordinal contract."""

from collections import Counter

import pytest

from scripts import handoff_scope as q


def sample():
    def item(role, cause):
        return {"role": role, "cause": cause, "explains": "影响", "object": "obj"}

    return q.project(
        q.FORMAT_V4,
        [item("primary", "主因"), item("secondary", "其他"), item("secondary", "旧案")],
    )


def answer(*index):
    return {
        "first": index[0] if index else 0,
        "moves": [
            {"index": i, "quote": {1: "主因", 2: "其他", 3: "旧案"}[i], "basis": "证据"}
            for i in index
        ],
    }


def test_arm_isolation_and_design():
    p = sample()
    R, F, S, SF = [q.prompt(p, a) for a in q.ARMS]
    assert S.replace(q.form.RULE, "") == R
    assert SF.replace(q.form.RULE, "") == F
    assert R.replace(q.VARIANT["B"], q.VARIANT["C"]) == F
    assert S.replace(q.VARIANT["B"], q.VARIANT["C"]) == SF
    jobs = Counter(map(tuple, q.design().values()))
    assert jobs == {(s, a, r): 1 for s in q.slots() for a in q.ARMS for r in (1, 2)}
    assert len(jobs) == 296


@pytest.mark.parametrize("choices", [(), (3,), (2,), (2, 3)])
def test_exact_appendix_and_ordinal(choices):
    paper = sample()
    out = q.inspect(paper, "SF", answer(*choices))
    assert out["first"] == (choices[0] if choices else 0)
    main, note = q.partition(paper, out)
    assert note == [paper["初稿"][i - 1] for i in choices]
    assert sorted(main + note, key=lambda r: r["index"]) == paper["初稿"]
    assert "旧案" not in q.h.encode(out)
    assert q.partition(paper, None) == (paper["初稿"], [])


@pytest.mark.parametrize(
    "invalid",
    [
        answer(3, 2),
        answer(2, 2),
        answer(1),
        answer(2) | {"first": 3},
        answer(2) | {"first": True},
        answer() | {"first": 3},
    ],
)
def test_reject_inconsistent_first_or_primary(invalid):
    with pytest.raises(ValueError):
        q.inspect(sample(), "R", invalid)


def test_quote_must_identify_specific_row():
    paper = sample()
    for c in ("未给出", "旧案旧案"):
        paper["初稿"][2]["cause"] = c
        with pytest.raises(ValueError):
            q.inspect(paper, "R", answer(3))
