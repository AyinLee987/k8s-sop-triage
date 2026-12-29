import json

import pytest

from scripts import history_relay as relay


def test_prompt_forwarding_is_exact_and_no_action_or_caller_needed():
    record = {
        "root_causes": [
            {"object": "cartservice", "cause": "a\n期", "evidence": ["x", "y"]}
        ],
        "explanation": "s\nt",
        "not_causes": [{"object": "catalog", "why": "old"}],
        "unexplained": ["?"],
        "history": ["early user damage"],
    }
    (a, b, c), sizes = relay.project(record)
    assert a == {"root_causes": record["root_causes"], "explanation": "s\nt"}
    assert b == {**a, "history": record["history"]}
    assert c == record
    n = len(json.dumps(a, ensure_ascii=False))
    assert sizes == [len(json.dumps(x, ensure_ascii=False)) - n for x in [b, c]]
    assert relay.blind(b)["rest"] == ["early user damage", "s\nt"]
    assert relay.blind(b) == relay.blind({**a, "notes": record["history"]})
    with pytest.raises(ValueError):
        relay.project({**record, "notes": []})


def sample():
    forms = {}
    ledger = {}
    for k, (slot, arm, _) in relay.score.design().items():
        included = slot in relay.score.links.REVEAL
        forms[k] = {
            "causes": "A",
            "placement": "M" if included else "-",
            "status": "",
            "cost": [1, 1, 0],
        }
        if included:
            ledger[k] = (
                ["W", "M", 20, 45] if arm in ("notes", "history") else ["D", "D", 0, 25]
            )
    return forms, ledger


def test_multiple_runs_at_one_scene_are_not_extra_scenes():
    forms, ledger = sample()
    stats = relay.stats(ledger, forms)
    assert stats["scenes"] == 6
    assert [len(s) for s in stats["incomplete"]] == [6, 6, 0]
    assert stats["all"]["n"] == 56
    assert [v["M"] for v in stats["all"]["grade"]] == [0, 28, 56]
    assert stats["all"]["chars"] == [560, 1960]
    assert stats["arms"]["notes"]["grade"][1]["M"] == 14


@pytest.mark.parametrize(
    "line",
    [
        None,
        ["M", "W", 12, 13],
        ["D", "M", True, 45],
        ["W", "W", 0, 5],
        ["H", "M", 5, 6],
    ],
)
def test_ledger_requires_original_M_and_no_unexplained_information_loss(line):
    forms, ledger = sample()
    if line is None:
        del ledger["01"]
    else:
        ledger["01"] = line
    with pytest.raises(ValueError):
        relay.stats(ledger, forms)
