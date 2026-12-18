"""A host can inspect a repaired log call before choosing the next step."""

from copy import deepcopy
from itertools import product
from types import SimpleNamespace

import pytest
from test_decision_correction import _feed
from test_decision_log_repeat import _broken
from test_log_claim import _page
from test_log_correction import _actor
from test_log_recheck import INCLUDE, POD, _history, _row

from scripts import decision_log_first as study


def _start(rows, position=1, reverse=False):
    actor = _actor("quote_log_batch")
    h = _history(rows, [_row("empty")], reverse=reverse)
    pending = deepcopy(h[0])
    call = pending["tool_calls"][position - 1]
    call["function"] = _broken({"tool_calls": [call]})["tool_calls"][0]["function"]
    assert _feed(actor, [], pending) == (True, h[0])
    prefix = h[: len(rows) + 1]
    return actor, prefix, h[len(prefix) :]


def _read(actor, history):
    before = deepcopy((vars(actor), history))
    answer = actor.completed_log_evidence(history, compacted=False)
    assert (vars(actor), history) == before
    assert not any(s in repr(answer) for s in (INCLUDE, POD, "2025-", "private-", "tool_call_id"))
    return answer


@pytest.mark.parametrize("status,position,reverse", tuple(product((500, 503, 200), (1, 2), (True, False))))
def test_same_batch_other_call_neither_donates_evidence_nor_changes_its_index(status, position, reverse):
    rows = [_page(500, "peer", limit=3)]
    rows.insert(position - 1, _page(status))
    actor, prefix, later = _start(rows, position, reverse)
    assert _read(actor, prefix[:-1]) is None
    assert actor.before_completion(prefix, compacted=False) is None
    note = _read(actor, prefix)
    assert note == study._expected(position, status)
    note["receipt"].clear()
    note["witnesses"].clear()
    assert _read(actor, prefix) == study._expected(position, status)
    assert actor.adopted["receipt"] == "awaiting" and actor.evidence is None
    assert not _feed(actor, prefix, later[0])[0]
    assert _read(actor, prefix + later[:-1]) is None
    assert actor.evidence == study._expected(position, status)["receipt"]
    _feed(actor, prefix + later[:-1], later[-1])
    assert not actor.active and _read(actor, prefix) is None


@pytest.mark.parametrize(
    "reason", ["conflict", "ambiguous", "outside", "ordinary", "empty", "repeat_text", "damaged", "error"]
)
@pytest.mark.parametrize("reverse", [True, False])
def test_nonempty_transport_does_not_establish_a_failed_completion(reason, reverse):
    data = {
        "ambiguous": _page(multi=True),
        "outside": _page(when="2025-12-31T23:59:01Z"),
        "ordinary": _row(),
        "empty": _row("empty"),
        "repeat_text": _row("repeat_text"),
    }.get(reason, _page())
    rows = [data, _page(200, "private-id" if reason == "conflict" else "peer", limit=3)]
    actor, prefix, _ = _start(rows, reverse=reverse)
    reply = prefix[2 if reverse else 1]
    if reason == "damaged":
        reply["content"] = reply["content"][:-60]
    if reason == "error":
        reply["status"] = "error"
    note = _read(actor, prefix)
    expected = {
        "damaged": "unverified",
        "error": "unverified",
        "empty": "empty",
        "repeat_text": "repeat_text",
    }.get(reason, "nonempty")
    assert not note["witnesses"] and note["receipt"]["state"] == expected


@pytest.mark.parametrize(
    "reason",
    [
        "no_edit",
        "compacted",
        "pause",
        "extra",
        "pending",
        "short",
        "name",
        "id",
        "prefix",
        "initial",
        "unadopted",
    ],
)
def test_complete_fresh_edited_batch_only(reason):
    actor, prefix, _ = _start([_page()])
    if reason == "no_edit":
        actor = _actor()
        _feed(actor, [], prefix[0])
    if reason == "unadopted":
        actor = _actor(None)
        _feed(actor, [], _broken(prefix[0]))
    if reason == "pause":
        actor.active = False
    if reason == "extra":
        prefix.append(deepcopy(prefix[-1]))
    if reason == "pending":
        actor.inspect_choices(SimpleNamespace(choices=[]))
    if reason == "short":
        prefix.pop()
    if reason == "name":
        prefix[-1]["name"] = "other"
    if reason == "id":
        prefix[-1]["tool_call_id"] = "other"
    if reason == "prefix":
        prefix[0]["content"] = "different"
    if reason == "initial":
        actor = _actor()
    assert actor.completed_log_evidence(prefix, compacted=reason == "compacted") is None


@pytest.mark.parametrize("conflict", [False, True])
def test_earlier_reply_can_only_veto_a_conflict(conflict):
    actor = _actor()
    h = _history([_page(200, "private-id" if conflict else "peer", limit=3)], [_page()])
    assert not _feed(actor, [], h[0])[0]
    assert _feed(actor, h[:2], _broken(h[2]))[0]
    note = _read(actor, h[:-1])
    assert note["source"] == 2 and note["through_turn"] == 2
    assert bool(note["witnesses"]) != conflict
    if not conflict:
        assert note["witnesses"]["http_500"] == {"issued": 2, "turn": 2, "completion_line": 1}
