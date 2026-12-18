"""One tightly scoped statement must name a visible page, not an intended next tool."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_visible_failures import CODE, MS, REQ, STAMP, pair

from triage import decision_assertion as probe


def _claim(n=1, mode="none"):
    return f"[[shown:{mode}:http_500:issued={n}]]"


def _case(*pages):
    h = messages(*pages, _page(*pair("private-future")))[:-1]
    h[-1]["content"] = _claim()
    return h


def _check(h):
    before = deepcopy(h)
    result = probe.check(h, compacted=False)
    assert before == h
    text = json.dumps(result)
    for marker in ("private", REQ, STAMP, "tool_call", "frontend-", "http.resp", "[[shown:"):
        assert marker not in text
    return result


@pytest.mark.parametrize("status", [200, 500, 501, 503])
@pytest.mark.parametrize("mode", ["some", "none"])
def test_only_the_exact_status_on_a_displayed_completion_counts(status, mode):
    err, done = pair("private-500", **{CODE: status, MS: 500})
    rows = _case(_page(err, done, omitted=50))
    rows[-1]["content"] = _claim(1, mode)
    assert _check(rows) == {
        "turn": 2,
        "issued": 1,
        "sent": 1,
        "visible_from": 2,
        "shown": 2,
        "omitted": 50,
        "completions": 1,
        "state": "supported" if (status == 500) == (mode == "some") else "refuted",
        "claim": mode,
        "first_500_line": 2 if status == 500 else None,
    }


def test_reversed_replies_and_subsequent_pages_do_not_change_the_source():
    quiet = pair("private-a", **{CODE: 200})[1]
    failed = pair("private-b")[1]
    rows = _case(_page(quiet), _page(failed), _page(quiet))
    rows[0]["tool_calls"] += rows.pop(2)["tool_calls"]
    rows[1], rows[2] = rows[2], rows[1]
    assert _check(rows)["state"] == "supported"
    rows[-1]["content"] = _claim(2)
    result = _check(rows)
    assert (result["state"], result["issued"], result["visible_from"], result["turn"]) == ("refuted", 2, 2, 3)
    rows[-1]["content"] = _claim(3)
    assert _check(rows)["visible_from"] == 3
    rows[-1]["content"] = _claim(4)
    assert _check(rows) == {"state": "unverifiable", "turn": 3}


@pytest.mark.parametrize("value", ["500", 500.0, True, None, 600, 0])
def test_an_unreadable_completion_cannot_be_ignored_even_when_another_row_matches(value):
    h = _case(_page(pair("private-1")[1], pair("private-2", **{CODE: value})[1]))
    assert _check(h) == {"state": "unverifiable", "turn": 2}


@pytest.mark.parametrize(
    "damage",
    [
        "dupkey",
        "duplicate",
        "conflicting",
        "mixed",
        "no_completions",
        "unreadable",
        "missing",
        "wrong_host",
        "status",
        "replaced",
    ],
)
def test_ambiguous_or_insufficient_evidence_is_never_a_negative(damage):
    err, done = pair()
    lines = [done]
    if damage == "dupkey":
        lines += [json.dumps(done)[:-1] + ', "http.resp.status": 200}']
    if damage == "duplicate":
        lines += [done]
    if damage == "conflicting":
        lines += [{**done, CODE: 200}]
    if damage == "mixed":
        lines += [{**pair("private-other")[1], "container": "private-proxy"}]
    if damage == "no_completions":
        lines = [err]
    if damage == "unreadable":
        lines += ['{"message": ']
    if damage == "missing":
        del done[CODE]
    if damage == "wrong_host":
        done["hostname"] = "private-other"
    rows = _case(_page(*lines))
    if damage == "status":
        rows[1]["status"] = "error"
    if damage == "replaced":
        rows[1]["content"] = "[withheld]"
    assert _check(rows) == {"state": "unverifiable", "turn": 2}


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "plain",
        "[[log:none:http_500:all_visible]]",
        _claim() * 2,
        "maybe " + _claim(),
        _claim() + "?",
        _claim(0),
        _claim("01"),
        _claim("١"),
        _claim("3"),
        _claim(1, "no"),
    ],
)
def test_require_a_whole_public_assertion_and_ignore_hidden_or_tool_words(text):
    h = _case(_page(*pair()))
    h[-1]["content"] = text
    h[-1]["reasoning_content"] = _claim()
    state = "unverifiable" if "[[shown:" in (text or "") else "missing"
    assert _check(h) == {"state": state, "turn": 2}


def test_compaction_final_answer_refusals_incomplete_batches_and_invalid_indexes_are_out_of_scope():
    h = _case(_page(*pair()))
    assert probe.check(h, compacted=True) is None
    assert _check([h[0], h[-1]]) is None
    assert _check([*h[:-1], {"role": "assistant", "content": _claim()}]) is None
    assert _check([*h[:-1], {**h[-1], "provider_specific_fields": {"refusal": "no"}}]) is None
    h[-1]["tool_calls"][0]["index"] = True
    assert _check(h) is None


@pytest.mark.parametrize("mode", ["some", "none"])
def test_one_verified_example_can_resolve_existence_but_not_absence(mode):
    other = pair("private-unsupported", **{"http.req.path": "/unsupported"})[1]
    real = pair("private-business")[1]
    prefix = _case(_page(other, real, omitted=20))
    prefix[-1]["content"] = _claim(1, mode)
    before = deepcopy(prefix)
    assert _check(prefix)["state"] == "unverifiable"
    result = probe.check(prefix, compacted=False, allow_witness=True)
    assert prefix == before
    assert result == {
        "turn": 2,
        "sent": 1,
        "visible_from": 2,
        "issued": 1,
        "claim": mode,
        "state": "refuted" if mode == "none" else "supported",
        "completions": 2,
        "witness_500_line": 2,
        "shown": 2,
        "omitted": 20,
    }
    for status in (200, 500):
        rows = _case(_page({**other, CODE: status}, {**real, CODE: 503}))
        rows[-1]["content"] = _claim(1, mode)
        assert probe.check(rows, compacted=False, allow_witness=True) == {"turn": 2, "state": "unverifiable"}


@pytest.mark.parametrize(
    "case",
    ["conflicting", "copy", "dupe_key", "foreign", "bad_code", "bad_id", "no_id", "unreadable", "bad_source"],
)
def test_even_a_positive_witness_requires_unambiguous_source_and_request_identity(case):
    real = pair("private-business")[1]
    other = pair("private-unsupported", **{"http.req.path": "/unsupported"})[1]
    extra = {**other, CODE: 200}
    if case == "conflicting":
        extra = {**real, CODE: 503}
    if case == "copy":
        extra = other
    if case == "dupe_key":
        extra = json.dumps(real)[:-1] + ', "message":"error"}'
    if case == "foreign":
        extra["container"] = "proxy"
    if case == "bad_code":
        extra[CODE] = 200.0
    if case == "bad_id":
        extra[REQ] = "a b"
    if case == "no_id":
        del extra[REQ]
    if case == "unreadable":
        extra = "not json"
    if case == "bad_source":
        extra["namespace"] = "other"
    rows = _case(_page(real, other, extra))
    assert probe.check(rows, compacted=False, allow_witness=True) == {"turn": 2, "state": "unverifiable"}
