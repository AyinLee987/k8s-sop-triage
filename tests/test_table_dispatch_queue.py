"""The local queue reports only the decision prefix and its coordinates."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import entry
from test_table_columns import _REDUCED, _service, _table
from test_tool_localization_query import _raw

from scripts import review_queue
from triage import table_dispatch


def _record(pattern=None):
    return _raw(
        [entry(), _service(pattern=pattern)],
        [_table("services", _REDUCED, count=2, pattern=pattern), entry()],
    )


@pytest.mark.parametrize("pattern", [None, "private-match"])
def test_freeze_then_bind_reverse_archive_positions_without_exposing_projections(pattern):
    raw = _record(pattern)
    raw["tool_calls"].reverse()
    old = deepcopy(raw)
    entry = review_queue.freeze(raw)
    (check,) = entry["column_checks"]
    assert (check["issued"], check["call"], check["prior_issued"], check["prior_call"]) == (3, 2, 2, 3)
    assert check["action"] == ("verify" if pattern else "preview")
    assert check["turn"] == check["visible_from"] == 2
    assert entry["priority"] and entry["group"] == "tools"
    note = review_queue.markdown(review_queue.build([{"source": "trace.json", "ticket": "local", **entry}]))
    assert "#2" in note and "#3" in note and ("匹配的行" in note) == bool(pattern)
    for token in ("private-", ".metadata.name", "SYNTH_1", "GROUP29", "tool_call_id"):
        assert token not in note + json.dumps(entry)
    assert old == raw


def test_future_reply_and_ledger_cannot_supply_or_invalidate_a_past_proposal():
    raw = _record()
    index = {c["tool_call_id"]: i for i, c in enumerate(raw["tool_calls"], 1)}
    messages = raw["messages"]
    original = table_dispatch.checks(messages, index)
    assert len(original) == 1 and table_dispatch.checks(messages[:-3], index) == original
    for msg in messages[-3:]:
        msg["content"] = "different outcome"
    for tool in raw["tool_calls"]:
        tool["result"] = {}
    assert table_dispatch.checks(messages, index) == original
    # Suppressing the visible diagnostic instead must remove that proposal.
    for msg in messages[:5]:
        if msg["role"] == "tool":
            msg["content"] = "unknown"
    assert not table_dispatch.checks(messages, index)
