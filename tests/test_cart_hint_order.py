"""Order and attribution of cart hints in wholly synthetic, completed conversations."""

import json
from copy import deepcopy

import pytest
from test_cart_experiment import tagged
from test_cart_retry_evidence import pair_pages
from test_cart_rpc_rejection import PRIVATE
from test_log_funnel import POD

from triage import cart_experiment, cart_feedback, cart_retry_evidence

_RETRY = {"retry_call", "retry_turn", "retry_visible_from", "outcome", "evidence"}


def _audit(data):
    from triage.cart_hint_followup import audit

    before = deepcopy(data)
    issue, count = cart_experiment.check(data, cart_feedback.MODE)
    assert issue is None
    rows = audit(data)
    assert data == before
    assert isinstance(rows, list) and len(rows) == count
    indexed = {row["call"]: row for row in rows}
    assert len(indexed) == count
    for row in rows:
        assert all(type(row[key]) is int for key in ("call", "turn", "visible_from"))
        assert row["next"] in {"logs", "tools", "other", "final"}
        assert ("match" in row) == (row["kind"] == "ping")
        if row.get("match") not in {"next_turn", "later"}:
            assert not _RETRY.intersection(row)
    text = json.dumps(rows, allow_nan=False)
    for private in (
        POD,
        PRIVATE,
        "synthetic-",
        "private-browser",
        "private-interlude",
        "2026-01-02",
        "health",
        "request complete",
        "exclude_filter",
        "tool_call_id",
        "tool_call_metadata",
        "http.req.id",
        "LOG QUERY METADATA",
        cart_feedback.KEY,
        cart_feedback._HINTS["ping"],
    ):
        assert private not in text
    return indexed


def _position(row, kind, turn, visible, following):
    assert (row["kind"], row["turn"], row["visible_from"], row["next"]) == (kind, turn, visible, following)


def _paired(row, match, call, turn, visible):
    assert row["match"] == match and row["outcome"] == "compared"
    assert (row["retry_call"], row["retry_turn"], row["retry_visible_from"]) == (call, turn, visible)
    first, second = pair_pages()
    assert row["evidence"] == cart_retry_evidence.compare(*first, *second)
    assert row["evidence"]["resolved"] == 1


def _conversation(data, *messages):
    data.update(messages=list(messages), num_llm_calls=sum(m["role"] == "assistant" for m in messages))


def _parallel(data, offset, *, reverse=False):
    history = data["messages"]
    first, left, second, right = history[offset : offset + 4]
    first["tool_calls"].extend(second["tool_calls"])
    replies = [right, left] if reverse else [left, right]
    _conversation(data, *history[:offset], first, *replies, *history[offset + 4 :])


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("history", ["messages", "conversation_history", "both"])
def test_join_by_id_keeps_original_call_numbers_and_counts_one_hint_per_reply(reverse, history):
    data = tagged(*pair_pages())
    if reverse:
        data["tool_calls"].reverse()
    if history != "messages":
        data["conversation_history"] = deepcopy(data["messages"])
        if history != "both":
            del data["messages"]
    rows = _audit(data)
    first, second = (2, 1) if reverse else (1, 2)
    _position(rows[first], "ping", 1, 2, "logs")
    _paired(rows[first], "next_turn", second, 2, 3)
    _position(rows[second], "quote", 2, 3, "final")


def test_final_reply_does_not_imply_a_followup_request():
    first, _ = pair_pages()
    row = _audit(tagged(first))[1]
    _position(row, "ping", 1, 2, "final")
    assert row["match"] == "no_exact_request"


@pytest.mark.parametrize("reverse", [False, True])
def test_parallel_requests_are_already_issued_whichever_response_returns_first(reverse):
    data = tagged(*pair_pages())
    _parallel(data, 0, reverse=reverse)
    rows = _audit(data)
    _position(rows[1], "ping", 1, 2, "final")
    assert rows[1]["match"] == "issued_before_hint"
    _position(rows[2], "quote", 1, 2, "final")


@pytest.mark.parametrize("reverse", [False, True])
def test_a_request_issued_on_a_later_turn_can_still_precede_the_hint(reverse):
    data = tagged(*pair_pages())
    first, left, second, right, final = data["messages"]
    replies = [right, left] if reverse else [left, right]
    _conversation(data, first, second, *replies, final)
    rows = _audit(data)
    _position(rows[1], "ping", 1, 3, "final")
    assert rows[1]["match"] == "issued_before_hint"
    _position(rows[2], "quote", 2, 3, "final")


def test_next_turn_is_measured_from_delivery_and_not_from_the_request():
    data = tagged(*pair_pages())
    first, left, second, right, final = data["messages"]
    pause = {"role": "assistant", "content": "private-interlude", "token_count": 5}
    _conversation(data, first, pause, left, second, deepcopy(pause), right, final)
    rows = _audit(data)
    _position(rows[1], "ping", 1, 3, "logs")
    _paired(rows[1], "next_turn", 2, 3, 5)
    _position(rows[2], "quote", 3, 5, "final")


def test_intermediate_text_turn_does_not_move_a_later_request_forward():
    data = tagged(*pair_pages())
    first, left, second, right, final = data["messages"]
    pause = {"role": "assistant", "content": "private-interlude", "token_count": 4}
    _conversation(data, first, left, pause, second, right, final)
    row = _audit(data)[1]
    _position(row, "ping", 1, 2, "other")
    _paired(row, "later", 2, 3, 4)


def test_non_log_call_between_the_two_pages_changes_the_next_action_only():
    data = tagged(*pair_pages())
    cid, name = "private-interlude", "fetch_skill"
    fn = {"name": name, "arguments": "{}"}
    request = {"role": "assistant", "tool_calls": [{"id": cid, "function": fn}], "token_count": 4}
    response = {
        "role": "tool",
        "name": name,
        "tool_call_id": cid,
        "content": "private-interlude",
        "token_count": 7,
    }
    saved = {"status": "success", "params": {}, "data": response["content"]}
    data["tool_calls"].insert(1, {"tool_name": name, "tool_call_id": cid, "result": saved})
    first, left, second, right, final = data["messages"]
    _conversation(data, first, left, request, response, second, right, final)
    rows = _audit(data)
    assert set(rows) == {1, 3}
    _position(rows[1], "ping", 1, 2, "tools")
    _paired(rows[1], "later", 3, 3, 4)


@pytest.mark.parametrize("parallel", [True, False])
def test_two_hints_must_not_share_one_followup(parallel):
    first, second = pair_pages()
    data = tagged(first, first, second)
    if parallel:
        _parallel(data, 0, reverse=True)
    rows = _audit(data)
    assert rows[1]["match"] == rows[2]["match"] == "ambiguous"
    assert rows[3]["kind"] == "quote"


@pytest.mark.parametrize("parallel", [True, False])
def test_two_candidates_are_ambiguous_even_when_first_was_immediate(parallel):
    first, second = pair_pages()
    data = tagged(first, second, second)
    if parallel:
        _parallel(data, 2, reverse=True)
    rows = _audit(data)
    assert rows[1]["match"] == "ambiguous"
    assert rows[2]["kind"] == rows[3]["kind"] == "quote"


@pytest.mark.parametrize("later_count", [0, 1, 2])
def test_prior_exact_request_takes_precedence_over_any_later_repetitions(later_count):
    first, second = pair_pages()
    data = tagged(second, first, *([second] * later_count))
    assert _audit(data)[2]["match"] == "issued_before_hint"


@pytest.mark.parametrize(
    "field,new_value",
    [
        ("limit", 4),
        ("filter", "request complete|request error"),
        ("exclude_filter", r"health|\bping\b"),
        ("exclude_filter", r"\bPiNg\b|health"),
        ("pod_name", "frontend-other"),
        ("start_time", "2026-01-02T14:00:01Z"),
        ("end_time", "2026-01-02T14:02:01Z"),
    ],
)
def test_a_different_but_valid_log_query_cannot_count_as_the_proposed_edit(field, new_value):
    first, (params, body) = pair_pages()
    if field != "limit":
        body = body.replace(params[field], new_value)
    data = tagged(first, ({**params, field: new_value}, body))
    rows = _audit(data)
    _position(rows[1], "ping", 1, 2, "logs")
    assert rows[1]["match"] == "no_exact_request"
    assert rows[2]["kind"] == "quote"


def test_argument_member_order_does_not_change_the_identity_of_the_request():
    data = tagged(*pair_pages())
    fn = data["messages"][2]["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    fn["arguments"] = json.dumps(dict(reversed(list(params.items()))), indent=2)
    _paired(_audit(data)[1], "next_turn", 2, 2, 3)


def test_two_different_limits_unambiguously_link_to_their_own_out_of_order_retries():
    first, second = pair_pages()
    wider = [({**params, "limit": 4}, body) for params, body in (first, second)]
    data = tagged(first, *wider, second)
    rows = _audit(data)
    _position(rows[1], "ping", 1, 2, "logs")
    _paired(rows[1], "later", 4, 4, 5)
    _paired(rows[2], "next_turn", 3, 3, 4)
