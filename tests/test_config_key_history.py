import pytest

from scripts import config_key_history as keys


def test_counts_over_the_fixed_learning_cases():
    ledger = keys.h.get(keys.FILE)
    s = keys.summarize(ledger)
    assert s["text"] == 24 and s["text_keys"] == 40
    assert s["projection"] == 54 and s["lookup"] == 5 and s["lookup_keys"] == 6
    assert s["empty"] == 1 and s["no_hit"] == 0
    assert s["text_no_prior"] == s["lookup_no_prior"] == s["not_literal"] == 0
    assert (
        sum(x["objects"] == 0 for x in ledger["FL02-r1"] if x["kind"] == "projection")
        == 1
    )


@pytest.mark.parametrize(
    "row",
    [
        {"name": "RATE_A", "value": "5"},
        {"k": "RATE_A", "v": "5"},
        {"n": "RATE_A", "v": "5"},
        "RATE_A=5",
    ],
)
def test_aliases_keep_key_value_pairs(row):
    assert keys.assigned("RATE_A", [row])
    assert not keys.assigned("RATE", [row])
    assert keys.values([row], "RATE_A") == ["5"]


def test_prior_result_excludes_its_query_same_turn_and_unverified_reply():
    r = {"turn": 2, "call": 3, "kind": "jq", "visible_from": 3, "category": "nonempty"}
    args = {"kind": "deployments", "jq_expr": "RATE_A"}
    data = {"results": [{"name": "svc", "env": [{"name": "RATE_A", "value": "5"}]}]}
    key = "RATE_A"
    assert keys.earliest(key, 3, [(r, None)]) == []
    assert keys.earliest(key, 3, [(r, (args, {"results": [{"name": "svc"}]}))]) == []
    actual = [(r, (args, data))]
    assert keys.earliest(key, 2, actual) == []
    assert keys.earliest(key, 3, actual) == [[2, 3, "deployments"]]


def test_positions_follow_call_identity_in_parallel():
    history = [
        {
            "role": "assistant",
            "tool_calls": [{"id": s, "function": {"arguments": s}} for s in "ab"],
        }
    ]
    archive = [{"tool_call_id": s} for s in "ba"]
    assert list(keys.lines(history, archive)) == [(1, 2, "a"), (1, 1, "b")]


def test_same_turn_support_would_be_invalid():
    data = keys.h.get(keys.FILE)
    row = next(r for r in data["FL05-r3"] if r["kind"] == "lookup")
    row["fields"][0]["sources"][0][0] = row["turn"]
    with pytest.raises(ValueError):
        keys.summarize(data)
