"""Paired evidence only. Test fixtures are synthetic and no command is evaluated."""

import json

import pytest
from test_itbench_receipt_edges import _call, _reply, _turn, _user
from test_itbench_receipts import _install

from scripts import itbench_arguments as audit
from scripts import itbench_receipts as base

BAD = r'{"command":["私有\q"]}'
GOOD = r'{"command":["私有\\q"]}'
COL = len(BAD.split("q")[0].encode()) + 1


def _reject(cid, *, error="invalid escape", row=1, col=COL):
    event = _reply(cid)
    event["payload"]["output"] = (
        f'failed to parse function arguments: Error("{error}", line: {row}, column: {col})'
    )
    return event


def _scan(*events):
    records = [_user(), _turn(), *events]
    result = audit.scan(iter(records))
    for key, value in base.scan(records)["counts"].items():
        assert result["counts"][key] == value
    for secret in ("私有", "sensitive", "command", "invalid escape"):
        assert secret not in str(result)
    return result


def test_distinct_target_first_issue_and_first_visible_rejection():
    result = _scan(
        _call("a"),
        _call("b"),
        _reply("a", 1),
        _reply("b", 2),
        _turn(),
        _call("sensitive", BAD),
        _call("x", BAD),
        _reject("x"),
        _reject("sensitive"),
        _turn(),
        _call("y", GOOD),
        _reply("y"),
    )
    c = result["counts"]
    assert c["args_unknown"] == c["link_to_escape"] == c["link_from_object"] == 2
    assert c["distinct_candidates"] == c["located_candidates"] == 1
    assert c["located"] == c["one_escape_zero"] == 2
    assert c["distinct_followups"] == c["sessions_located"] == 1
    assert (result["first_issued"], result["first_known"]) == (3, 4)
    assert result["positions"][0] == {
        "issued": 3,
        "line": 8,
        "receipt": 11,
        "reason": "escape",
        "argument_line": 1,
        "byte_column": COL,
        "followup": {"next": 5, "state": "zero", "form": "object", "one_escape": True},
    }


@pytest.mark.parametrize(
    "value,kind",
    [
        (None, "absent"),
        (False, "not_text"),
        ("[]", "not_object"),
        ("{}", "empty"),
        ('{"a":{"b":2,"b":3}}', "duplicate"),
        ('{"a":NaN}', "nonstandard"),
        ('{"a":}', "value"),
        ('{"a":1,}', "key"),
        (r'{"a":"\q"}', "escape"),
        ('{"a":1 "b":2}', "comma"),
        ('{"a":1} {}', "extra"),
    ],
)
def test_no_inference_from_missing_exit_code(value, kind):
    result = _scan(_call("sensitive", value), _reply("sensitive", metadata=False))
    assert result["counts"]["joint_" + kind + "_unknown"] == 1
    assert result["first_issued"] is result["first_known"] is None
    assert not result["positions"]


@pytest.mark.parametrize("code,kind", [(False, "unknown"), (0, "zero"), (1, "nonzero")])
def test_command_output_cannot_supply_a_protocol_marker(code, kind):
    response = _reply("a", code)
    body = json.loads(response["payload"]["output"])
    body["output"] = _reject("a")["payload"]["output"]
    response["payload"]["output"] = json.dumps(body)
    counts = _scan(_call("a", BAD), response)["counts"]
    assert counts["joint_escape_" + kind] == 1
    assert counts.get("conflicting_exit", 0) == int(kind != "unknown")
    assert counts["located"] == 0


@pytest.mark.parametrize(
    "damage",
    [
        "prefix",
        "duplicate",
        "after",
        "id",
        "column",
        "row",
        "reason",
        "other_tool",
        "syntax_only",
        "type",
        "other_segment",
        "stale",
        "valid",
    ],
)
def test_exact_id_tool_segment_text_order_and_position_needed(damage):
    call, reply = _call("x", BAD), _reject("x")
    if damage == "other_tool":
        call["payload"]["name"] = "apply_patch"
    if damage == "valid":
        call["payload"]["arguments"] = GOOD
    if damage == "id":
        reply = _reject("y")
    if damage == "prefix":
        reply["payload"]["output"] = "sensitive" + reply["payload"]["output"]
    if damage == "after":
        reply["payload"]["output"] += "\n"
    if damage == "column":
        reply = _reject("x", col=BAD.index("q") + 1)
    if damage == "row":
        reply = _reject("x", row=2)
    if damage == "reason":
        reply = _reject("x", error="expected value")
    if damage == "type":
        reply["payload"]["output"] = [reply["payload"]["output"]]
    events = [call, reply]
    if damage == "other_segment":
        events.insert(1, _user())
    if damage == "duplicate":
        events.append(reply)
    if damage == "stale":
        events.reverse()
    if damage == "syntax_only":
        events.pop()
    assert not _scan(*events)["positions"]


@pytest.mark.parametrize(
    "later,state,repaired",
    [
        ([], "none", False),
        ([_turn(), _user(), _call("b", GOOD), _reply("b")], "boundary", False),
        ([_call("b", GOOD), _reply("b")], "same_context", False),
        ([_turn(), _call("b"), _reply("b")], "zero", False),
        ([_turn(), _call("b", GOOD), _reply("b", 1)], "nonzero", True),
        ([_turn(), _call("b", GOOD)], "unknown", True),
        ([_turn(), _call("b", GOOD[:-1] + ',"workdir":"elsewhere"}'), _reply("b")], "zero", False),
        (
            [_turn(), _call("b", BAD), _reply("b", metadata=False), _turn(), _call("c", GOOD), _reply("c")],
            "unknown",
            False,
        ),
    ],
)
def test_only_first_new_context_shell_and_whole_argument_equality(later, state, repaired):
    [entry] = _scan(_call("a", BAD), _reject("a"), *later)["positions"]
    assert entry["followup"]["state"] == state
    assert entry["followup"].get("one_escape", False) is repaired


def test_parser_limit_cannot_be_counted_as_a_syntax_error(monkeypatch):
    def exhausted(_raw):
        raise RecursionError

    monkeypatch.setattr(audit.holmes_io, "parse_json", exhausted)
    assert audit._argument("[") == ("limit", None)


def test_multiline_and_parallel_sibling():
    [row] = _scan(_call("a", "\n" + BAD), _call("b", GOOD), _reject("a", row=2), _reply("b"))["positions"]
    assert row["argument_line"] == 2 and row["followup"] == {"state": "none"}


def test_source_only_failure_and_no_false_candidate_attribution():
    counts = _scan(_call("a", BAD), _reply("a", 2), _turn(), _call("b"), _reply("b"))["counts"]
    assert counts["link_from_escape"] == counts["link_to_object"] == counts["candidate_object_zero"] == 1
    assert counts["located"] == 0


@pytest.mark.parametrize(
    "raw,line,col,reason",
    [
        ("", 1, 0, "blank"),
        (" \t\r\n ", 2, 1, "whitespace"),
        ('{"私有": ', 1, 11, "unfinished_value"),
        ('{"a":\n', 2, 0, "unfinished_value"),
    ],
)
def test_eof_coordinates_are_capped_at_the_end(raw, line, col, reason):
    reply = _reject("x", error="EOF while parsing a value", row=line, col=col)
    [row] = _scan(_call("x", raw), reply)["positions"]
    assert row["reason"] == reason


@pytest.mark.parametrize(
    "raw,reason,col",
    [
        (None, "a value", 0),
        ("", "a list", 0),
        ("", "a value", 1),
        ('{"a":}', "a value", 5),
        ('"x', "a string", 2),
        ("\v", "a value", 1),
    ],
)
def test_do_not_turn_missing_or_other_failures_into_blank(raw, reason, col):
    reply = _reject("x", error="EOF while parsing " + reason, col=col)
    assert not _scan(_call("x", raw), reply)["positions"]


def test_multiple_parents_share_the_next_identical_rejection():
    def reject(cid):
        return _reject(cid, error="EOF while parsing a value", col=0)

    c = _scan(
        _call("a", ""),
        _call("b", ""),
        reject("b"),
        reject("a"),
        _turn(),
        _call("c", ""),
        reject("c"),
        _turn(),
        _call("d"),
        _reply("d", 2),
    )["counts"]
    assert c["same_reason_again"] == 2
    assert c["sessions_repeated_identically"] == c["distinct_identical_rejections"] == 1
    assert c["distinct_followups"] == 2
    assert c["distinct_after_blank_rejected"] == c["distinct_after_object_nonzero"] == 1


def test_cli_is_aggregate_only(monkeypatch, capsys):
    _install(monkeypatch)
    base.main(["--fetch", "pilot"], analyze=audit.scan)
    out = capsys.readouterr().out
    assert json.loads(out)["groups"]["pilot"]["form_object"] == 9
    assert "positions" not in out and "sensitive" not in out
