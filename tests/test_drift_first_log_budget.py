"""Synthetic old-log candidates and paired evidence controls. Never mask the source record."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_after_time import _open
from test_drift_prefix_logs import _later
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_log_arguments import FIXED, SECRET
from test_tool_localization_query import _raw

from scripts import drift_first_log_budget as check
from triage import drift_prompt


def _history(*batches):
    rows = _raw(*batches)["messages"]
    for msg in rows:
        msg["token_count"] = 1000 if msg["role"] == "tool" else 10
    return rows


def _slots(rows):
    _, issued = drift_prompt._checked_history(rows)
    return check.candidates(rows, issued)


def test_only_old_linked_log_pages_are_counted_before_the_first_observed_problem():
    history = _history([_later(), query(ADDRESS)], [_time(), _open()], [_later()])
    before = deepcopy(history)
    result = check.audit(history)
    assert before == history
    assert result["prior_logs"] == result["prior_other"] == result["replaceable"] == 1000
    assert result["tokens"] == 4040 and result["pages"] == 1
    assert result["latest_logs"] == 2000 and result["latest_other"] == 0
    assert result["tokens_256"] == 3296 and result["tokens_64"] == 3104
    assert result["actions"] == result["retained"] == 1
    assert all(key not in json.dumps(result) for key in (SECRET, FIXED["pod_name"], "boutique", "other text"))
    assert check.audit(_history([_later()], [_later()])) is None


def test_reverse_arrival_uses_call_id_and_keeps_both_tied_findings():
    history = _history([query(ADDRESS), _later()], [query(IP, err=BAD_IP), _time()])
    history[3:5] = history[3:5][::-1]
    history[6:8] = history[6:8][::-1]
    slots = _slots(history[:-1])
    assert set(slots) == {2} and history[slots[2]]["tool_call_id"] == history[2]["tool_calls"][1]["id"]
    sizes = check.audit(history)
    assert sizes["retained"] == 1 and sizes["cited"] == sizes["actions"] == 2
    assert sizes["latest_other"] == sizes["latest_logs"] == 1000


@pytest.mark.parametrize(
    "bad", ["status", "code", "error", "zero", "small", "echo", "id", "source", "footer", "counter", "bare"]
)
def test_unclear_diagnostics_empty_or_unverified_pages_keep_their_original_slot(bad):
    rows = _history([_later()], [_time()])[:-1]
    assert _slots(rows) == {1: 3}
    msg = rows[3]
    if bad == "status":
        msg["status"] = "no_data"
    elif bad == "code":
        msg["return_code"] = 1
    elif bad == "error":
        msg["error"] = "explicit"
    elif bad == "zero":
        msg["content"] = ""
    elif bad == "small":
        msg["token_count"] = 256
    elif bad == "echo":
        fn = rows[2]["tool_calls"][0]["function"]
        fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), "limit": 999999})
    elif bad == "id":
        msg["content"] = msg["content"].replace(msg["tool_call_id"], "different")
    elif bad == "source":
        msg["content"] = msg["content"].replace("- Pod: ", "- Pod: other-")
    elif bad == "footer":
        msg["content"] = msg["content"][:-50]
    elif bad == "counter":
        msg["content"] = msg["content"].replace("Display:", "Hidden:")
    elif bad == "bare":
        msg["content"] = "other text"
    assert not _slots(rows)


def test_estimates_include_placeholder_charges_and_do_not_know_the_answer(monkeypatch):
    rows = _history([_open()], [_time()])[:-1]
    rows[-1]["token_count"] = check._CAP - 200
    data = check.split(rows)
    assert data["fits_with_refs_64"] == 1 and data["fits_with_refs_256"] == 0
    assert _slots(rows) == {1: 3}
    # A new checker could depend on a prior page. Count loss, never tailor
    # the preview to reveal which message it cited.
    monkeypatch.setattr(check.decision_drift, "_completed_actions", lambda *_: [{"issued": 2, "prior": [1]}])
    changed = check.split(rows)
    assert changed["retained"] == 0 and changed["fits_64"] == 1 and changed["fits_with_refs_64"] == 0
    assert changed["replaceable"] == data["replaceable"]


def test_never_use_error_pages_or_the_current_batch_for_savings():
    rows = _history([_time()], [_later()])[:-1]
    assert _slots(rows) == {}
    assert check.split(rows)["replaceable"] == 0
    with pytest.raises((ValueError, KeyError)):
        check.split(rows[:-1])
