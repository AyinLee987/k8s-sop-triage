"""Synthetic inputs for the fixed-evidence replay."""

from collections import Counter

import pytest

from scripts.harness_fixed import (
    DESIGN,
    counts,
    draft,
    schedule,
    validate,
    validate_order,
)


def test_block_randomization_keeps_every_cell():
    rows = schedule()
    validate_order(rows)
    for rep in (1, 2):
        group = [r for r in rows if r["rep"] == rep]
        assert len(group) == 12
        assert Counter(r["case"] for r in group) == dict.fromkeys(DESIGN, 6)
    with pytest.raises(ValueError):
        validate_order(rows[:12] + rows[:12])


def test_evidence_invariant_and_quoted_verbatim():
    data = ({"report": {}}, ["abc" * 5000, "unaltered words", "hidden"])
    plain, proof = draft(data, [1, 2], "")
    changed, other = draft(data, [1, 2], "compare")
    assert other == proof
    assert len(proof[0]["text"]) == 12000
    assert plain == changed.replace("\n核查指令：compare", "")
    assert "hidden" not in plain
    result = {"move": 0, "issued": 2, "quote": "unaltered words", "reason": "relevant"}
    assert validate(result, proof, 2) == "ok"
    assert validate({**result, "issued": 1}, proof, 2) == "bad_quote"
    assert validate({**result, "quote": "altered claim"}, proof, 2) == "bad_quote"
    assert validate({**result, "quote": "unalter"}, proof, 2) == "bad_quote"
    assert validate({**result, "move": True}, proof, 2) == "bad_action"
    assert validate({**result, "move": 3}, proof, 2) == "bad_action"


def test_complete_matching_and_invalid_decisions():
    rows = schedule()
    support = {}
    for slot, row in enumerate(rows):
        row.update(
            slot=slot,
            move=(2 if row["rep"] == 2 else None),
            proof_hash=str(row["pair"]),
        )
        support[str(slot)] = "insufficient"
    for case, table in counts(rows, support).items():
        for cell in table:
            assert cell[DESIGN[case][0]] == cell["base"]
            assert cell["base"] == {
                "moves": [None, 2],
                "correct": 1,
                "invalid": 1,
                "wrong_move": 0,
                "supported": 0,
            }
    rows[0]["proof_hash"] = "mismatch"
    with pytest.raises(ValueError):
        counts(rows, support)
