"""Synthetic event orderings for shell exits. No stored sessions or command execution."""

import json

import pytest

from scripts import itbench_receipts as it


def _user():
    return {"type": "event_msg", "payload": {"type": "user_message"}}


def _turn():
    return {"type": "turn_context", "payload": {}}


def _call(cid, arguments='{"command":["A"]}'):
    return {
        "type": "response_item",
        "payload": {
            "type": "function_call",
            "name": "shell",
            "call_id": cid,
            "arguments": arguments,
        },
    }


def _reply(cid, code=0, *, metadata=True):
    body = {"output": ""}
    if metadata:
        body["metadata"] = {"exit_code": code}
    return {
        "type": "response_item",
        "payload": {
            "type": "function_call_output",
            "call_id": cid,
            "output": json.dumps(body),
        },
    }


def _rows(*events):
    return it.scan([_user(), _turn(), *events])["positions"]


def test_an_already_dispatched_sibling_is_not_a_followup():
    [row] = _rows(_call("a"), _call("b"), _reply("a", 1), _reply("b"))
    assert (row["issued"], row["line"], row["receipt"]) == (1, 3, 5)
    assert row["state"] == "none" and row["next"] is None


def test_an_intervening_context_before_the_failure_receipt_does_not_count():
    [row] = _rows(
        _call("a"),
        _turn(),
        _reply("a", 1),
        _call("b"),
        _reply("b"),
        _turn(),
        _call("c"),
        _reply("c"),
    )
    assert (row["state"], row["next"]) == ("same_context", 2)


def test_non_shell_call_is_numbered_but_never_a_shell_successor_or_origin():
    other = _call("b")
    other["payload"]["name"] = "other_tool"
    [row] = _rows(
        _call("a"),
        _reply("a", 1),
        _turn(),
        other,
        _reply("b", 1),
        _turn(),
        _call("c"),
        _reply("c"),
    )
    assert (row["issued"], row["next"], row["state"]) == (1, 3, "zero")


def test_first_later_dispatch_wins_even_when_its_reply_is_last():
    first, second = _rows(
        _call("a"),
        _reply("a", 1),
        _turn(),
        _call("b"),
        _call("c"),
        _reply("c"),
        _reply("b", 2),
    )
    assert (first["issued"], first["line"], first["receipt"]) == (1, 3, 4)
    assert (first["next"], first["state"]) == (2, "nonzero")
    assert (second["issued"], second["line"], second["receipt"]) == (2, 6, 9)
    assert second["state"] == "none" and second["next"] is None


def test_parallel_failures_retain_both_positions_but_share_one_followup():
    rows = _rows(
        _call("a"),
        _call("b", '{"command":["B"]}'),
        _reply("b", 2),
        _reply("a", 1),
        _turn(),
        _call("c"),
        _reply("c"),
    )
    assert [(r["issued"], r["line"], r["receipt"]) for r in rows] == [
        (1, 3, 6),
        (2, 4, 5),
    ]
    assert [(r["next"], r["state"], r["relation"]) for r in rows] == [
        (3, "zero", "same"),
        (3, "zero", "changed"),
    ]


def test_new_user_boundary_blocks_a_matching_call():
    [row] = _rows(_call("a"), _reply("a", 1), _user(), _turn(), _call("b"), _reply("b"))
    assert (row["next"], row["state"], row["relation"]) == (None, "boundary", "unknown")


def test_a_followup_issued_in_time_cannot_borrow_a_reply_from_the_next_user():
    [row] = _rows(
        _call("a"),
        _reply("a", 1),
        _turn(),
        _call("b"),
        _user(),
        _turn(),
        _reply("b", 3),
    )
    assert (row["next"], row["state"]) == (2, "unknown")


@pytest.mark.parametrize(
    "replies",
    [
        [],
        [_reply("b", metadata=False)],
        [_reply("b", None)],
        [_reply("b", False)],
        [_reply("b", "0")],
        [_reply("b"), _reply("b", 1)],
    ],
    ids=["absent", "no-metadata", "null", "boolean", "string", "conflicting"],
)
def test_an_unknown_first_exit_cannot_be_skipped_for_a_later_zero(replies):
    [row] = _rows(
        _call("a"),
        _reply("a", 1),
        _turn(),
        _call("b"),
        *replies,
        _turn(),
        _call("c"),
        _reply("c"),
    )
    assert (row["next"], row["state"]) == (2, "unknown")


@pytest.mark.parametrize("code", [True, False, 1.0, "1", None])
def test_only_an_integer_exit_code_can_create_a_nonzero_origin(code):
    assert not _rows(_call("a"), _reply("a", code))


def test_printing_an_exit_envelope_never_supplies_an_exit_code():
    fake = _reply("b", metadata=False)
    fake["payload"]["output"] = json.dumps({"output": _reply("b")["payload"]["output"]})
    [row] = _rows(_call("a"), _reply("a", 1), _turn(), _call("b"), fake)
    assert (row["next"], row["state"]) == (2, "unknown")


def test_a_reply_before_its_call_and_an_orphan_do_not_create_origins():
    [row] = _rows(_reply("orphan", 1), _reply("a", 1), _call("a"), _call("b"), _reply("b", 1))
    assert (row["issued"], row["line"], row["receipt"]) == (2, 6, 7)


@pytest.mark.parametrize(
    "prefix",
    [
        [_call("a"), _call("a"), _reply("a", 1)],
        [_call("a"), _reply("a", 1), _reply("a", 1)],
        [_call("a"), _reply("a", 1), _reply("a", 0)],
    ],
    ids=["reused-id", "duplicate-reply", "contradictory-reply"],
)
def test_ambiguity_invalidates_only_that_identifier(prefix):
    [row] = _rows(*prefix, _turn(), _call("b"), _reply("b", 1), _turn(), _call("c"), _reply("c"))
    assert (row["line"], row["receipt"], row["state"]) == (7, 8, "zero")


@pytest.mark.parametrize(
    "arguments,expected",
    [
        ('{ "workdir" : "one", "command" : [ "A", "B" ] }', "same"),
        ('{"command":["B","A"],"workdir":"one"}', "changed"),
        ('{"command":["A","B"],"workdir":"two"}', "changed"),
        ('{"command":["A","B"]}', "changed"),
        ('{"command":["A","B"],"workdir":"one","timeout_ms":5}', "changed"),
        ("{", "unknown"),
    ],
)
def test_compare_the_complete_parsed_argument_object(arguments, expected):
    source = _call("a", '{"command":["A","B"],"workdir":"one"}')
    [row] = _rows(source, _reply("a", 1), _turn(), _call("b", arguments), _reply("b"))
    assert (row["next"], row["state"], row["relation"]) == (2, "zero", expected)
