"""Exercise pending mixed-tool edits using only synthetic messages and local checks."""

import json
from copy import deepcopy

import pytest
from test_dispatch_review_mixed import _other
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_query import ADDRESS, query
from test_log_arguments import FIXED, broken
from test_log_filter_guard import CONFLICT
from test_query_visibility import PRIVATE
from test_table_columns import _REPAIRED, _service
from test_table_dispatch import _prefix, _reduced
from test_trajectory_cost import SECRET, result

from triage import dispatch_draft, dispatch_review

_ORDER = ("other", "table", "verify", "endpoint", "log")


def _mixed(order=_ORDER):
    scope = {"label": "app=private-label"}
    calls = {
        "other": _other(),
        "table": _reduced(**scope),
        "verify": result(params=CONFLICT),
        "endpoint": query(SECOND),
        "log": result(params=FIXED),
    }
    messages = _prefix([_bad(), _other(), _service(**scope)], [_other()], [calls[k] for k in order])
    pending = messages[-1]
    pending["content"] = "private-assistant-message"
    for i, request in enumerate(pending["tool_calls"]):
        request.update(index=i, type="function")
    pending["tool_calls"][order.index("log")]["function"]["arguments"] = broken()
    return messages, {
        "table": {**calls["table"]["result"]["params"], "columns": _REPAIRED},
        "endpoint": {**calls["endpoint"]["result"]["params"], "jq_expr": CORRECT},
        "log": FIXED,
    }


def _safe(draft):
    public = json.dumps(draft.summary(), ensure_ascii=False, allow_nan=False) + repr(draft)
    for marker in (
        SECRET,
        PRIVATE,
        "private-",
        CONFLICT["pod_name"],
        "boutique",
        "2025-",
        "PORT_27",
        "SYNTH_1",
        ".addresses",
        ".metadata",
        '"arguments"',
        '"tool_calls"',
    ):
        assert marker not in public


@pytest.mark.parametrize("order", [_ORDER, _ORDER[::-1], ("endpoint", "log", "table", "verify", "other")])
@pytest.mark.parametrize("reverse_replies", [True, False])
def test_all_three_edits_preserve_every_other_request_and_their_original_order(order, reverse_replies):
    messages, repaired = _mixed(order)
    if reverse_replies:
        messages[3:6] = reversed(messages[3:6])
    before = deepcopy(messages)
    draft = dispatch_draft.prepare(messages)
    _safe(draft)
    assert messages == before
    assert draft.state == "ready"
    assert draft.positions == tuple(n for n, key in enumerate(order, 1) if key in repaired)

    expected = deepcopy(before[-1])
    for pos in draft.positions:
        arguments = draft.message["tool_calls"][pos - 1]["function"]["arguments"]
        assert json.loads(arguments) == repaired[order[pos - 1]]
        expected["tool_calls"][pos - 1]["function"]["arguments"] = arguments
    # This also checks unchanged argument bytes on the verify-only and unrelated requests.
    assert draft.message == expected

    prefix = [*messages[:-1], draft.message]
    checked = dispatch_review.plan(prefix)
    assert checked.state == "ready"
    (notice,) = checked.items
    assert notice.summary["action"] == "verify" and notice.summary["category"] == "log_filter"
    assert notice.summary["position"] == order.index("verify") + 1
    repeated = dispatch_draft.prepare(prefix)
    _safe(repeated)
    assert repeated.state == "unchanged" and repeated.message is None and repeated.positions == ()
    assert messages == before and draft.message == expected


def test_draft_never_aliases_the_original_or_a_second_draft():
    messages, _ = _mixed()
    before = deepcopy(messages)
    first = dispatch_draft.prepare(messages)
    second = dispatch_draft.prepare(messages)
    assert first.state == second.state == "ready"
    expected = deepcopy(first.message)
    assert expected == second.message
    # Mutate edited and untouched requests, including every nested function.
    for req in first.message["tool_calls"]:
        req["function"]["arguments"] = "private-changed"
        req["id"] = "private-replaced"
    first.message["tool_calls"].clear()
    first.message["content"] = "private-overwritten"
    assert messages == before
    assert second.message == expected
    _safe(first)


def test_manual_checks_and_an_unknown_tool_alone_do_not_create_a_replacement():
    messages = _prefix(
        [_service(pattern="private-text"), _bad()],
        [query(ADDRESS), _other(), result(params=CONFLICT), _reduced(pattern="private-text")],
    )
    before = deepcopy(messages)
    review = dispatch_review.plan(messages)
    assert [n.summary["action"] for n in review.items] == ["verify"] * 3
    draft = dispatch_draft.prepare(messages)
    _safe(draft)
    assert draft.state == "unchanged" and draft.message is None and draft.positions == ()
    assert messages == before
