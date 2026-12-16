"""Synthetic parallel requests for pre-dispatch log advice. No tools or replies are required."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import broken
from test_log_filter_guard import CONFLICT

from triage import log_filter_guard as guard

_TOOL = "fetch_pod_logs"
_SENT = json.dumps(CONFLICT)


def _request(n, arguments=_SENT, *, name=_TOOL):
    return {"id": f"private-call-{n}", "type": "function", "function": {"name": name, "arguments": arguments}}


def _batch(*requests):
    return {"role": "assistant", "content": "private-thought", "tool_calls": list(requests)}


def _warning(position, field=None):
    return {"position": position, "source": "quoted" if field else "sent", "action": "verify", "field": field}


def _check(message, *expected):
    original = deepcopy(message)
    actual = guard.before_dispatch(message)
    assert message == original
    assert type(actual) is tuple and actual == expected
    assert all(type(item) is dict and type(item["position"]) is int for item in actual)
    rendered = json.dumps(actual, ensure_ascii=False, allow_nan=False)
    for private in ("private-", CONFLICT["pod_name"], CONFLICT["namespace"], "2025-"):
        assert private not in rendered.lower()


@pytest.mark.parametrize("field", ["filter", "exclude_filter", "start_time", "end_time"])
def test_original_positions_include_other_tools_and_silent_log_requests(field):
    message = _batch(
        _request(1, name="kubernetes_jq_query"),
        _request(2, broken(CONFLICT, field)),
        _request(3, json.dumps({**CONFLICT, "exclude_filter": "timeout"})),
        _request(4, broken(CONFLICT, replacement="")),
        _request(5),
    )
    _check(message, _warning(2, field), _warning(5))


def test_optional_identities_may_agree_and_duplicate_queries_keep_distinct_positions():
    request = _request(1)
    del request["type"]
    for part in (request, request["function"]):
        part.update(tool_call_id=request["id"], tool_name=_TOOL, name=_TOOL, data="", images=[])
    _check(_batch(request, _request(2)), _warning(1), _warning(2))


@pytest.mark.parametrize(
    "message",
    [
        None,
        [],
        {},
        {"role": "assistant"},
        _batch(),
        _batch(_request(1)) | {"role": "tool"},
        _batch(_request(1)) | {"role": "user"},
        {"role": "assistant", "tool_calls": (_request(1),)},
        {"role": "assistant", "tool_calls": _request(1)},
        _batch(_request(1), None),
        _batch(_request(1), _request(1, name="private-other")),
        *(_batch(_request(1), _request(2) | {"id": bad}) for bad in ("", "  ", None, 3, [])),
        *(_batch(_request(1), _request(2) | {"function": bad}) for bad in (None, [], {}, {"name": " "})),
    ],
)
def test_ambiguous_batches_retract_even_an_earlier_warning(message):
    _check(message)


@pytest.mark.parametrize("part", ["request", "function"])
@pytest.mark.parametrize(
    "key,value",
    [
        ("tool_call_id", "private-other"),
        ("tool_name", "private-other"),
        ("name", "private-other"),
        ("type", "custom"),
        ("params", {}),
        ("result", {}),
        ("tool_coach_hint", "private-hint"),
        ("endpoint_query_hint", "private-hint"),
        ("data", "private-data"),
        ("images", ["private-image"]),
    ],
)
def test_conflicting_request_metadata_suppresses_only_its_own_warning(part, key, value):
    current = _request(2)
    target = current if part == "request" else current["function"]
    target[key] = value
    _check(_batch(_request(1), current, _request(3)), _warning(1), _warning(3))
