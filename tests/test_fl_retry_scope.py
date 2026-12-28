from types import SimpleNamespace

import pytest

from scripts.fl_retry_scope import opportunity, public_counts


def action(turn, scope="demo", selection=()):
    return SimpleNamespace(
        turn=turn,
        scope=scope,
        selection=selection,
        shape=SimpleNamespace(
            address_index=False, address_key="ips", endpoint_fields=None
        ),
    )


@pytest.mark.parametrize(
    ("turn", "scope", "selection", "expected"),
    [
        (1, "demo", (), "no_prior_error"),
        (2, "prod", (), "different_scope"),
        (2, "demo", None, "unparsed"),
        (2, "demo", ("x",), "different_filter"),
        (3, "demo", (), "eligible"),
    ],
)
def test_not_every_later_query_repeats_a_failed_access(
    turn, scope, selection, expected
):
    previous = [(action(1), {"issue": "address_index", "visible_from": 2})]
    assert opportunity(action(turn, scope, selection), previous) == expected


def test_untested_and_no_address_do_not_enter_denominator():
    req = action(2)
    prior = [(action(1), {"issue": "untested_address", "visible_from": 2})]
    assert opportunity(req, prior) == "no_prior_error"
    prior[0][1]["issue"] = "address_index"
    req.shape.address_key = None
    assert opportunity(req, prior) == "no_address"


def test_intent_review_counts_only_public_explanations_through_next_dispatch():
    rows = [
        {"role": "assistant", "content": "investigate", "tool_calls": [{"id": "a"}]},
        {"role": "tool", "tool_call_id": "a", "content": "evidence"},
        {"role": "tool", "tool_call_id": "b", "content": "parallel"},
        {
            "role": "assistant",
            "content": " ",
            "reasoning_content": "hidden",
            "tool_calls": [{"id": "c"}],
        },
        {"role": "assistant", "content": "too late"},
    ]
    assert public_counts(rows, "a") == (1, 0)
    rows[3]["content"] = "retry"
    assert public_counts(rows, "a") == (1, 1)
