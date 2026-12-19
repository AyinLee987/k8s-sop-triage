"""Only synthetic visible messages. No fixtures from the historical archive."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP, query
from test_endpoint_retry import BOTH, FINAL, GUARDED, PARTIAL
from test_endpoint_retry_visibility import _messages
from test_query_visibility import PRIVATE

from triage import endpoint_dispatch as dispatch

FIRST = IP.replace("ready", "hosts")
SECOND = IP.replace("ready", "peers")
MEMBERS = ".items[]|{e:[.endpoints[]?|{a:[.addresses[].ip],ready:.conditions.ready}],p:[.ports[]?|.port]}"
CORRECT = SECOND.replace(".ip", "")


def _prefix(*batches):
    messages, indices = _messages(*batches)
    last = max(i for i, m in enumerate(messages) if m.get("tool_calls"))
    return messages[: last + 1], indices


def _choices(messages, indices):
    before = deepcopy((messages, indices))
    choices = dispatch.plan(messages, indices)
    assert (messages, indices) == before
    for p in choices:
        assert (p.status == "offer") == bool(p.expression)
        for secret in (PRIVATE, "tool_call", "jq_expr", ".items", "metadata.", "Cannot index"):
            assert secret not in repr(p) + json.dumps(p.summary())
    return choices


def _next(*batches):
    (item,) = _choices(*_prefix(*batches))
    return item


def _bad(expr=FIRST, **changes):
    return query(expr, err=BAD_IP, **changes)


@pytest.mark.parametrize("expr", [SECOND, MEMBERS, "[" + MEMBERS + "]", SECOND.replace(".ip", " .ip ")])
def test_only_three_characters_are_removed(expr):
    p = _next([_bad()], [query(expr)])
    assert p.expression == expr.replace(".ip", "")
    assert p.summary() == {"call": 2, "turn": 2, "status": "offer", "reason": "drop_ip", "controls": [1]}


def _filtered(expr, name):
    return expr.replace("|", "|select(.metadata.name==" + json.dumps(name) + ")|", 1)


def test_literals_are_untouched_even_when_they_look_like_the_same_access():
    name = PRIVATE + ' ".addresses[].ip" {,}'
    blocked = _next([_bad(_filtered(FIRST, name))], [query(_filtered(SECOND, name))])
    assert blocked.reason == "selector_conflict" and blocked.expression is None

    def either(expr, literal):
        # Only the second branch could match a real object. The first must
        # still survive byte-for-byte, including spaces and .ip in the name.
        return _filtered(expr, literal).replace(")|", ' or .metadata.name=="edge")|', 1)

    p = _next([_bad(either(FIRST, name))], [query(either(SECOND, name))])
    assert p.expression == either(CORRECT, name)
    q = _next([_bad(either(FIRST, name))], [query(either(SECOND, name.replace(" ", "")))])
    assert q.reason == "different_filter"


@pytest.mark.parametrize("field", ["namespace", "field_selector", "label_selector", "kind"])
def test_do_not_transfer_evidence_across_scopes(field):
    messages, indices = _prefix([_bad()], [query(SECOND)])
    fn = messages[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.loads(fn["arguments"]) | {field: "endpoints" if field == "kind" else "other"}
    choices = _choices(messages, indices)
    if field == "kind":
        assert not choices
    else:
        assert choices[0].reason == "different_scope"


@pytest.mark.parametrize(
    "before",
    [
        query(FIRST),
        query(FIRST, version="v1", err=BAD_IP),
        _bad(notes=["partial"]),
        query(FIRST, err=BAD_IP.replace('"ip"', '"id"')),
        query(FIRST, err=BAD_IP.replace('"ip"', '"id" with string "ip"')),
        query(FIRST, err=BAD_IP + " after another error"),
        query(FIRST, err=BAD_IP, kind="endpoints", version="v1"),
        _bad(FIRST.replace(".ip", ".id")),
    ],
)
def test_no_verified_concrete_address_error(before):
    assert _next([before], [query(SECOND)]).status != "offer"


@pytest.mark.parametrize(
    "expr",
    [
        BOTH,
        GUARDED,
        PARTIAL,
        IP,
        SECOND.replace("peers", "READY"),
        MEMBERS.replace("ready:", "flag:").replace("{a:", "{ready:"),
        MEMBERS.replace("{e:", "{ready:"),
        MEMBERS.replace(".ports[]?", ".ports[]"),
        MEMBERS.replace("ready:.conditions.ready", "b:.addresses"),
        SECOND.replace("{peers", "{b:[.endpoints[]?.addresses[]?],peers"),
        SECOND.replace("{peers", "{e:[.endpoints[]?|{r:.conditions.ready}],peers"),
        SECOND.replace("peers", "healthy"),
        SECOND.replace("peers", "available"),
        SECOND.replace("peers", "count"),
    ],
)
def test_do_not_offer_extra_edits_or_potentially_misleading_projections(expr):
    assert _next([_bad()], [query(expr)]).status == "review"


@pytest.mark.parametrize(
    "expr,reason",
    [
        (FINAL, "character_length"),
        (IP.replace(".ip", ""), "readiness_not_filtered"),
        (PARTIAL, "unconfirmed_or_multiple"),
        (GUARDED, "unconfirmed_or_multiple"),
        (CORRECT, "no_access_risk"),
    ],
)
def test_review_reason_is_available_before_the_current_reply(expr, reason):
    p = _next([_bad()], [query(expr)])
    assert p.reason == reason and p.expression is None


def test_distinguish_a_dropped_field_from_a_repeated_issue():
    p = _next([_bad(MEMBERS)], [query(CORRECT)])
    assert p.reason == "field_omitted"


@pytest.mark.parametrize("bad_header", ["name", "id", "echo", "status", "transport", "metadata"])
def test_visible_echo_required_even_after_an_earlier_real_error(bad_header):
    messages, indices = _prefix([_bad()], [_bad(FIRST.replace("hosts", "addr"))], [query(SECOND)])
    response = messages[-2]
    if bad_header in ("name", "status"):
        response[bad_header] = PRIVATE
    elif bad_header == "transport":
        response["return_code"] = True
    elif bad_header == "id":
        response["content"] = response["content"].replace(response["tool_call_id"], "wrong")
    elif bad_header == "echo":
        response["content"] = response["content"].replace("addr", "ip", 1)
    else:
        response["content"] = response["content"].split("\n", 2)[-1]
    assert _choices(messages, indices)[0].reason == "unverified_history"


def test_a_newer_reply_or_parallel_disagreement_must_not_be_suppressed():
    good = query(FIRST.replace("hosts", "addr").replace(".ip", ""), [{"addr": ["example"]}])
    for rounds in (([_bad()], [good]), ([_bad(), good],), ([good, _bad()],)):
        assert _next(*rounds, [query(SECOND)]).reason == "conflicting_controls"
    assert _next([good], [_bad()], [query(SECOND)]).status == "offer"


def test_simultaneous_failures_are_not_visible_to_each_other():
    a, b = _choices(*_prefix([_bad(), _bad(SECOND)]))
    assert a.reason == b.reason == "first"
    p = _next([_bad(), _bad(FIRST.replace("hosts", "a"))], [query(SECOND)])
    assert p.controls == (1, 2) and p.status == "offer"


@pytest.mark.parametrize(
    "expr,reason",
    [
        (FIRST, "original_collision"),
        (FIRST + "   ", "original_collision"),
        (FIRST.replace(" ", "\t"), "original_collision"),
        (FIRST.replace(" ", ""), "original_collision"),
    ],
)
def test_no_rewrite_of_an_original_duplicate(expr, reason):
    assert _next([_bad()], [query(expr)]).reason == reason


@pytest.mark.parametrize("version", ["v1", "discovery.k8s.io/v1"])
def test_a_prior_candidate_collision_matters_even_when_its_reply_is_unverified(version):
    assert _next([query(CORRECT, version=version)], [_bad()], [query(SECOND)]).reason == "candidate_collision"


@pytest.mark.parametrize("same", [SECOND, SECOND.replace(".ip", ".ip "), CORRECT, CORRECT + " "])
@pytest.mark.parametrize("reverse", [True, False])
def test_hold_parallel_collisions_regardless_of_order(same, reverse):
    batch = [query(SECOND), query(same)]
    if reverse:
        batch.reverse()
    choices = _choices(*_prefix([_bad()], batch))
    assert len(choices) == 2
    assert all(p.expression is None for p in choices)
    assert choices[int(reverse)].reason in {"original_collision", "candidate_collision"}


@pytest.mark.parametrize("key", ["field_selector", "label_selector"])
def test_incomplete_peer_with_nullable_selector_cannot_be_used_as_a_dedup_bypass(key):
    messages, indices = _prefix([_bad()], [query(SECOND), query(CORRECT)])
    fn = messages[-1]["tool_calls"][1]["function"]
    params = json.loads(fn["arguments"])
    assert params.pop(key) is None
    fn["arguments"] = json.dumps(params)
    assert _choices(messages, indices)[0].reason == "candidate_collision"


@pytest.mark.parametrize("invalid", ["{", None, [], {"kind": "endpointslices"}, '{"kind":"a","kind":"b"}'])
def test_never_offer_with_an_unknown_parallel_request(invalid):
    messages, indices = _prefix([_bad()], [query(SECOND), query(CORRECT)])
    messages[-1]["tool_calls"][1]["function"]["arguments"] = invalid
    assert _choices(messages, indices)[0].reason == "incomplete_batch"


def test_incomplete_round_does_not_supply_a_clean_control():
    messages, indices = _prefix([_bad(), query(CORRECT)], [query(SECOND)])
    del messages[3]
    assert _choices(messages, indices)[0].reason == "incomplete_batch"


def test_only_the_last_assistant_batch_can_receive_an_offer():
    messages, indices = _messages([_bad()], [query(SECOND)])
    assert not _choices(messages, indices)
    with pytest.raises(ValueError):
        dispatch.plan(messages[:-1], indices)
    with pytest.raises(ValueError):
        dispatch.plan([], indices)
    with pytest.raises(ValueError):
        dispatch.plan(messages[:5], {})


@pytest.mark.parametrize(
    "expr",
    [
        MEMBERS.replace("ready:.conditions.ready", "ready:.hostname"),
        SECOND.replace("{peers", "{READY:.metadata.name,peers"),
        MEMBERS.replace("p:[.ports[]?|.port]", "p:[.ports[]?|{ready:.port}]"),
    ],
)
def test_retained_ready_aliases_must_also_be_honest(expr):
    assert _next([_bad()], [query(expr)]).status == "review"


@pytest.mark.parametrize("reverse", [True, False])
def test_adding_a_second_failed_control_does_not_hide_an_omitted_port(reverse):
    batch = [_bad(MEMBERS), _bad()]
    assert _next(batch[::-1] if reverse else batch, [query(SECOND)]).reason == "field_omitted"


@pytest.mark.parametrize("field", ["field_selector", "label_selector"])
def test_empty_selectors_still_collide(field):
    messages, indices = _prefix([_bad()], [query(SECOND), query(CORRECT)])
    fn = messages[-1]["tool_calls"][1]["function"]
    fn["arguments"] = json.loads(fn["arguments"]) | {field: ""}
    assert _choices(messages, indices)[0].reason == "candidate_collision"


def test_equivalent_literal_escape_still_collides():
    known = _bad(_filtered(FIRST, "a"))
    changed = _filtered(CORRECT, "a").replace('"a"', r'"\u0061"')
    batch = [query(_filtered(SECOND, "a")), query(changed)]
    assert _choices(*_prefix([known], batch))[0].reason == "candidate_collision"
