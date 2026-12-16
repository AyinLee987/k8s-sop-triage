"""Issue-time checks use only the pending batch, even if the eventual empty receipt is lost."""

import json
from copy import deepcopy

import pytest
from test_log_filter_guard import CONFLICT
from test_log_retry_review import sample
from test_log_stages import POD, TERM, page

from scripts import log_retry_review as audit
from scripts import review_queue
from triage import log_filter_guard


def _request():
    return page(18, 16, 16, filter=TERM, exclude_filter=TERM.upper())


def _raw(*pages):
    raw = sample(*pages)
    for call, (_, body) in zip(raw["tool_calls"], pages, strict=True):
        call["result"]["data"] = body
    return raw


def _check(raw):
    before = deepcopy(raw)
    report = audit.audit(raw, check_filters=True)
    view = report.pop("filter_checks")
    assert report == audit.audit(raw)
    assert raw == before
    assert not any(token in json.dumps(view).lower() for token in (POD, TERM, "tool_call_id", "secret"))
    return view


def test_first_request_alert_does_not_depend_on_a_previous_result():
    raw = _raw(_request())
    view = _check(raw)
    (row,) = view["warnings"]
    assert row["previous_state"] == "first" and not row["overlap"]
    assert row["verified_empty"] and row["counts"] == {"total": 18, "matched": 16, "excluded": 16}
    assert row["request"] == {**log_filter_guard.before_dispatch(raw["messages"][0])[0], "turn": 1, "call": 1}
    assert view["counts"]["additional_tokens_once"] == 7
    changed = deepcopy(raw)
    changed["messages"][-1]["content"] = "changed final"
    changed["messages"][1]["content"] = "changed reply"
    (later,) = _check(changed)["warnings"]
    assert row["request"] == later["request"] and not later["verified_empty"] and later["counts"] is None


@pytest.mark.parametrize(
    "where,key",
    [
        ("call", "name"),
        ("call", "params"),
        ("call", "data"),
        ("result", "data"),
        ("result", "role"),
        ("result", "tool_call_id"),
        ("result", "tool_name"),
        ("message", "params"),
        ("message", "result"),
        ("message", "tool_name"),
        ("message", "images"),
        ("message", "tool_coach_hint"),
    ],
)
def test_conflicting_identity_or_payload_cannot_certify_the_empty_result(where, key):
    raw = _raw(_request())
    (before,) = _check(raw)["warnings"]
    call = raw["tool_calls"][0]
    {"call": call, "message": raw["messages"][1], "result": call["result"]}[where][key] = "secret"
    (row,) = _check(raw)["warnings"]
    assert not row["verified_empty"] and row["counts"] is None
    assert row["request"] == before["request"]


def test_no_double_count_when_prior_page_already_proves_zero():
    raw = _raw(page(), _request())
    raw["tool_calls"].reverse()
    view = _check(raw)
    (row,) = view["warnings"]
    assert row["overlap"] and row["request"]["call"] == 1
    assert view["counts"]["additional"] == 0 and view["counts"]["verified_empty"] == 1


def test_a_matched_row_that_passes_the_exclusion_conflicts_with_the_forecast():
    raw = _raw(page(18, 16, 15, filter=TERM, exclude_filter=TERM.upper()))
    (row,) = _check(raw)["warnings"]
    assert row["request"]["source"] == "sent"
    assert not row["verified_empty"] and row["counts"] is None


def test_parallel_receipts_in_reverse_order_do_not_change_batch_positions():
    raw = _raw(page(), _request())
    messages = raw["messages"]
    messages[0]["tool_calls"].extend(messages.pop(2)["tool_calls"])
    messages[1], messages[2] = messages[2], messages[1]
    raw["num_llm_calls"] -= 1
    raw["tool_calls"].reverse()
    (row,) = _check(raw)["warnings"]
    assert row["request"]["position"] == 2 and row["request"]["call"] == 1
    assert row["request"]["turn"] == 1 and row["visible_from"] == 2
    assert row["previous_state"] == "first" and row["verified_empty"]


def test_queue_links_the_request_without_promoting_its_position_or_changing_the_hint():
    from test_coach_experiment import _plain

    raw = _plain()
    raw["messages"][2]["tool_calls"][2]["function"]["arguments"] = json.dumps(CONFLICT)
    before = deepcopy(raw)
    row = review_queue.freeze(raw)
    (warning,) = row["filter_checks"]
    assert warning["position"] == warning["call"] == 3
    assert warning["turn"] == 1 and warning["source"] == "sent"
    assert len(row["hints"]) == 2 and raw == before
    note = review_queue.markdown(review_queue.build([{"source": "trace.json", "ticket": "local", **row}]))
    assert "发出前" in note and "每一行" in note
    assert "private" not in note and "private" not in json.dumps(row)
