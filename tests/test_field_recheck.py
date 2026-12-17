"""Match only equivalent later reads; never promote a prior receipt to a fresh result."""

from copy import deepcopy

import pytest
from test_decision_correction import _walk
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_query import BAD_IP, query
from test_tool_localization_query import _raw

from triage import field_recheck as check
from triage import log_retry, tool_evidence


def _good():
    return query(CORRECT, [{"peers": ["192.0.2.99"]}])


def _repeat():
    item = _good()
    item["result"]["data"] = log_retry.REPEAT_TEXT + ":\n\n"
    return item


def _view(messages, source=1):
    original = deepcopy(messages)
    data = check.review(messages, source=source)
    assert original == messages
    assert all(
        value not in repr(data)
        for value in ("secret", "192.0.2", "tool_call", "peers", "jq_expr", log_retry.REPEAT_TEXT)
    )
    return data


@pytest.mark.parametrize(
    "mode", ["full", "omit", "one", "reorder", "changed", "empty", "foreign", "other", "invalid", "extra"]
)
@pytest.mark.parametrize("pending", [True, False])
def test_match_exact_or_explicit_null_omissions(mode, pending):
    item = _good()
    params = item["result"]["params"]
    if mode in {"one", "omit"}:
        del params["field_selector"]
    if mode == "omit":
        del params["label_selector"]
    if mode == "reorder":
        item["result"]["params"] = dict(reversed(list(params.items())))
    if mode == "changed":
        params["jq_expr"] += " "
    if mode == "empty":
        params["field_selector"] = ""
    if mode == "foreign":
        params["namespace"] = "secret"
    if mode == "other":
        item["tool_name"] = "kubernetes_tabular_query"
    if mode == "extra":
        params["extra"] = None
    original = _raw([_good()], [item])["messages"]
    if mode == "invalid":
        original[-3]["tool_calls"][0]["function"]["arguments"] = "bad"
    note = _view(original[:-2] if pending else original)
    if mode in {"full", "omit", "one", "reorder"}:
        assert note["source"] == 1
        assert note["last"] == ([] if pending else [{"issued": 2, "turn": 2, "state": "nonempty"}])
        assert note["pending"] == ([2] if pending else [])
        assert note["advice"] == [check._PENDING if pending else check._SEPARATE]
    else:
        assert note is None


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("ok", "repeat_text"),
        ("success", "repeat_text"),
        ("failed", "repeat_text"),
        ("noecho", "unverified"),
        ("changed", "unverified"),
        ("body", "unverified"),
        ("status", "unverified"),
        ("empty", "empty"),
        ("actual", "nonempty"),
        ("index", "diagnostic"),
    ],
)
def test_refusal_like_content_does_not_identify_backend_activity(mode, expected):
    item = {
        "empty": query(CORRECT),
        "actual": _good(),
        "index": query(CORRECT, err=BAD_IP),
        "status": _good(),
    }.get(mode, _repeat())
    messages = _raw([_good()], [item])["messages"]
    reply = messages[-2]
    if mode == "success":
        reply["status"] = "success"
    if mode in ("failed", "status"):
        reply["status"] = "error"
    if mode == "noecho":
        reply["content"] = reply["content"].split(tool_evidence._END)[1]
    if mode == "changed":
        reply["content"] = reply["content"].replace("boutique", "secret")
    if mode == "body":
        reply["content"] += "private"
    result = _view(messages)
    assert result["last"] == [{"issued": 2, "turn": 2, "state": expected}]
    assert result["advice"] == [check._SEPARATE if expected in ("empty", "nonempty") else check._UNKNOWN]


@pytest.mark.parametrize("reverse", [True, False])
def test_return_order_cannot_resolve_conflicting_same_batch_probes(reverse):
    messages = _raw([_good(), _good()], [_repeat(), _good()], [query(SECOND)], [_good()])["messages"]
    if reverse:
        replies = [i for i, m in enumerate(messages) if m["role"] == "tool"]
        i, j = replies[2:4]
        messages[i], messages[j] = messages[j], messages[i]
    note = _view(messages[:-2])
    assert note["pending"] == [6]
    assert note["last"] == [
        {"issued": 3, "turn": 2, "state": "repeat_text"},
        {"issued": 4, "turn": 2, "state": "nonempty"},
    ]
    assert check._MULTIPLE in note["advice"] and "部分" in note["advice"][1]
    assert _view(messages)["last"] == [{"issued": 6, "turn": 4, "state": "nonempty"}]


@pytest.mark.parametrize("source", [-1, 0, True, 1.0, [], {}, None, "1", 2, 99])
def test_source_must_be_an_earlier_completed_query(source):
    assert _view(_raw([_good()], [_good()])["messages"], source) is None


@pytest.mark.parametrize(
    "mode", ["earlier", "sibling", "unknown", "interrupted", "pending", "paused", "wrongid"]
)
def test_incomplete_or_unrelated_attempts_are_not_mapped(mode):
    messages = _raw([_good()], [_good()])["messages"]
    source = 1
    if mode == "earlier":
        source = 2
    if mode == "sibling":
        messages = _raw([_good(), _good()])["messages"]
    if mode == "unknown":
        messages = _raw([query(SECOND)], [_good()])["messages"]
    if mode == "interrupted":
        del messages[-4]
    if mode == "pending":
        messages = messages[:-1]
    if mode == "paused":
        messages[-3]["pending_approval"] = False
    if mode == "wrongid":
        messages[-2]["tool_call_id"] = "wrong"
    assert _view(messages, source) is None


@pytest.mark.parametrize("final", [False, True])
def test_decision_hook_marks_recheck_without_changing_the_dispatched_message(final):
    original = _raw([_bad()], [query(SECOND)], [_repeat()])["messages"]
    actual = _raw([_bad()], [_good()], [_repeat()])["messages"]
    messages = [*original[:-4], *actual[-4:]]
    actor, steps = _walk(messages if final else messages[:-2], "fields")
    assert steps == [False, True, False] + ([False] if final else [])
    assert actor.adopted["issued"] == 2 and actor.adopted["receipt"] == "nonempty"
    note = actor.latest["recheck"]
    assert note["source"] == 2
    assert note["pending"] == ([] if final else [3])
    assert note["last"] == ([{"turn": 3, "issued": 3, "state": "repeat_text"}] if final else [])
