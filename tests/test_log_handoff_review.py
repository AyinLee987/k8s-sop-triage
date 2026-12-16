"""Independent, fabricated responses to the sealed questions. No archived reader material required."""

import json

import pytest

from experiments.log_sample import handoff as h
from experiments.log_sample import handoff_review as r


@pytest.fixture(scope="module")
def bank():
    return h.panels()


def raw(rows):
    return json.dumps(rows, ensure_ascii=False).encode()


def test_submission_before_reveal_is_exclusive_and_bound(tmp_path, bank):
    root = tmp_path / "new"
    h.export(bank, root)
    key, rows = next(iter(bank.items()))
    choices = raw([[item["id"], "A"] for item in rows])
    answers = raw([[item["id"], "U", "U"] for item in rows])
    with pytest.raises(ValueError, match="unverified handoff"):
        r.submit(root, bank, key, answers, final=True)
    r.submit(root, bank, key, choices, final=False)
    with pytest.raises(FileExistsError):
        r.submit(root, bank, key, choices, final=False)
    r.submit(root, bank, key, answers, final=True)
    with pytest.raises(FileExistsError):
        r.submit(root, bank, key, answers, final=True)
    with pytest.raises(ValueError, match="unverified handoff"):
        r.evaluate(root, bank)
    (root / (key + ".choices.json")).write_bytes(choices.replace(b'"A"', b'"B"'))
    with pytest.raises(ValueError):
        r._opened(root, key, rows)


def test_strict_choice_shape_and_no_reveals_with_a_wrong_key(bank):
    rows = next(iter(bank.values()))
    items = [[i["id"], "A"] for i in rows]
    for changed in (
        items[:-1],
        items + [items[0]],
        [items[1], *items[1:]],
        [[items[0][0], False], *items[1:]],
        [[items[0][0], "AB"], *items[1:]],
    ):
        with pytest.raises(ValueError):
            r._answers(rows, raw(changed), final=False)
    with pytest.raises(ValueError):
        r._panel(None, bank, "../unknown")
    with pytest.raises(ValueError):
        r._answers(rows, raw(items), final=True)


def test_score_does_not_reward_guessing_invisible_truth_or_wrong_citations():
    first = next(h.tickets())
    assert h.reachable(first) == ("A",)
    assert r.score(first, "B", ["N", "N"])["unsupported_clean"] == 1
    assert r.score(first, "B", ["U", "N"])["both_correct"] == 1
    assert r.score(first, "B", ["U", "N"])["resolved"] == 0
    assert r.score(first, "A", ["R999", "N"])["wrong_citation"] == 1
    assert r.score(first, "A", ["R999", "N"])["selected"] == 1
    assert r.score(first, "A", ["R999", "N"])["cited"] == 0
    answer = h.reference(first, "A")
    assert r.score(first, "A", answer)["cited"] == 1
    assert r.score(first, "A", [answer[0], "U"])["cited"] == 1
    assert r.score(first, "A", [answer[0], "U"])["both_correct"] == 0


def test_fixed_sides_recover_disjoint_halves_and_never_expand_expired_sources(tmp_path, bank):
    root = tmp_path / "comparison"
    h.export(bank, root)
    for key, rows in bank.items():
        action = {"original": "A", "wording": "B", "counts": "-"}[rows[0]["arm"]]
        r.submit(root, bank, key, raw([[row["id"], action] for row in reversed(rows)]), final=False)
        answers = [[row["id"], *h.reference(row["ticket"], action)] for row in rows]
        r.submit(root, bank, key, raw(answers), final=True)
    data = r.evaluate(root, bank)
    assert data["paired"]["original_to_wording"]["cited"] == {"gained": 12, "lost": 12, "both": 0, "neither": 0}
    for arm in h.ARMS:
        total = data["totals"][arm]
        assert total["both_correct"] == 33 and total["unknown_correct"] == total["unknown_required"]
        assert total["cited"] == total["selected"] == (0 if arm == "counts" else 12)
        assert total["used"] == (0 if arm == "counts" else 33)
        assert data["groups"][arm]["expired"]["resolved"] == 0
        assert data["groups"][arm]["full"]["resolved"] == 3
    assert data["receipt"] == r.evaluate(root, bank)["receipt"]
    (root / (key + ".round2.txt")).write_bytes(b"replaced")
    with pytest.raises(ValueError):
        r.evaluate(root, bank)
