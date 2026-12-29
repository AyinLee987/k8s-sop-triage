"""R244. Synthetic reports for independent and prior-aware review."""

from copy import deepcopy

import pytest

from scripts.symptom_self_review import evaluate


@pytest.fixture
def sample():
    paper = {
        "ticket": "用户反馈：商城页面明显变慢。",
        "list": [
            {"role": "primary", "explains": "目录查询额外等待。"},
            {"role": "secondary", "explains": "当期前端限流延长等待。"},
            {"role": "secondary", "explains": "之前有一次购物车报错。"},
        ],
        "previous": [3],
    }
    first = {
        "index": 2,
        "target_quote": "商城页面明显变慢",
        "impact_quote": "前端限流延长等待",
        "period": "current",
        "link": "target",
        "move": False,
        "revision": "same",
    }
    second = dict(
        first,
        index=3,
        impact_quote="一次购物车报错",
        period="prior",
        link="none",
        move=True,
    )
    return paper, {"items": [first, second]}


@pytest.mark.parametrize("shifted", [False, True])
@pytest.mark.parametrize(
    ("arm", "moves", "revisions", "changes"),
    [
        ("I", [3], ["hidden", "hidden"], []),
        ("I", [2], ["hidden", "hidden"], []),
        ("S", [3], ["same", "same"], []),
        ("S", [], ["same", "change"], [3]),
        ("S", [2, 3], ["change", "same"], [2]),
        ("S", [2], ["change", "change"], [2, 3]),
    ],
)
def test_revision_uses_original_indices(
    sample, shifted, arm, moves, revisions, changes
):
    paper, answer = sample
    for row, revision in zip(answer["items"], revisions, strict=True):
        row["move"] = row["index"] in moves
        row["revision"] = revision
        if shifted:
            row["index"] -= 1
    original = deepcopy(sample)
    assert evaluate(paper, arm, answer) == {
        "move": moves,
        "quotes": [
            [2, [0, 8], [2, 10], "current", "target"],
            [3, [0, 8], [3, 10], "prior", "none"],
        ],
        "shifted": shifted,
        "changes": changes,
    }
    assert sample == original


@pytest.mark.parametrize("shifted", [False, True])
@pytest.mark.parametrize(
    ("arm", "patch"),
    [
        ("I", {"revision": "same"}),
        ("I", {"revision": "change", "move": False}),
        ("S", {"revision": "hidden"}),
        ("S", {"revision": "change"}),
        ("S", {"revision": "same", "move": False}),
        ("S", {"revision": None}),
        ("S", {"move": 1}),
        ("S", {"extra": True}),
        ("S", {"impact_quote": "前端限流延长等待"}),
        ("S", {"target_quote": "购物车发生故障"}),
        ("X", {}),
    ],
)
def test_one_invalid_row_rejects_whole_answer(sample, shifted, arm, patch):
    paper, answer = sample
    first, second = answer["items"]
    if shifted:
        first["index"], second["index"] = 1, 2
    if arm == "I":
        first["revision"] = "hidden"
    second.update(patch)
    with pytest.raises(ValueError):
        evaluate(paper, arm, answer)


@pytest.mark.parametrize("indices", [(2,), (1,), (1, 3), (2, 2), (3, 2)])
def test_no_partial_repair(sample, indices):
    paper, answer = sample
    answer["items"] = [
        dict(row, index=i) for row, i in zip(answer["items"], indices, strict=False)
    ]
    with pytest.raises(ValueError):
        evaluate(paper, "S", answer)


def test_missing_revision_is_invalid_even_when_hidden(sample):
    paper, answer = sample
    first, second = answer["items"]
    first["revision"] = "hidden"
    del second["revision"]
    with pytest.raises(ValueError):
        evaluate(paper, "I", answer)


@pytest.mark.parametrize("arm", ["I", "S"])
def test_shifted_repair_rejects_quote_also_found_in_primary(sample, arm):
    paper, answer = sample
    for row in answer["items"]:
        row["index"] -= 1
        if arm == "I":
            row["revision"] = "hidden"
    paper["list"][0]["explains"] = "主因也涉及前端限流延长等待。"
    with pytest.raises(ValueError):
        evaluate(paper, arm, answer)
