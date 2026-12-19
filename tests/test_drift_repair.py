"""Strict same-decision checks, on public synthetic data only."""

import json
from copy import deepcopy

import pytest
from drift_repair_replay import audit
from test_drift_metadata import _REV
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_arguments import FIXED, broken
from test_log_filter_dispatch import _batch, _request
from test_query_arguments import broken as table_text
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced
from test_tool_localization_query import _raw

from triage import dispatch_draft, drift_repair


def _inspect(h):
    original = deepcopy(h)
    result = drift_repair.inspect(h, compacted=False)
    assert h == original and result["state"] == "ready"
    assert not any(w in repr(result) for w in ("tool_calls", "private", "boutique", "jq_expr", "metadata."))
    return result


def _log(text=None):
    return _request(7, broken() if text is None else text)


def test_later_omission_preview_is_not_credit_for_an_earlier_error():
    h = _raw([_service()], [_reduced()])["messages"]
    counts = audit(h)
    assert counts["first_drafts"] == counts["previews"] == 1
    assert counts["first_regular"] == counts["regular"] == counts["matched"] == 0


def test_position_in_pending_batch_is_not_global_issue_number():
    h = _prefix([_service()], [_reduced()])
    assert _inspect(h) == {"state": "ready", "turn": 2, "previews": [2], "actions": []}
    h[-1] = _batch(_request(5, "{}", name="other"), _log())
    assert _inspect(h)["actions"] == [
        {"issued": 3, "position": 2, "kind": "invalid_arguments", "check": "quotes"}
    ]


def test_verified_address_requires_a_prior_observation_and_same_scope():
    assert not _inspect(_prefix([_bad()]))["actions"]
    h = _prefix([_bad()], [query(SECOND)])
    [row] = _inspect(h)["actions"]
    assert row == {"issued": 2, "position": 1, "check": "address", "kind": "repeated_address_access"}


def test_missing_value_and_identical_sibling_cannot_be_filled():
    for msg in (_batch(_log(broken(replacement=""))), _batch(_log(), _request(8, json.dumps(FIXED)))):
        result = _inspect([msg])
        assert not result["previews"] and result["actions"][0]["check"] == "review"


def test_two_previews_do_not_become_a_single_edit():
    other = _request(8, table_text(), name="kubernetes_tabular_query")
    result = _inspect([_batch(_log(), other)])
    assert result["previews"] == [1, 2]
    assert [r["check"] for r in result["actions"]] == ["multiple"] * 2


def test_quote_reveals_another_problem_at_the_same_position():
    raw = table_text().replace("pods", "replicasets").replace(".metadata.name", _REV)
    h = [_batch(_request(1, raw, name="kubernetes_tabular_query"))]
    before = _inspect(h)
    assert before["previews"] == [1] and before["actions"][0]["check"] == "held"
    repaired = dispatch_draft.prepare(h, static_checks=True)
    assert _inspect([repaired.message])["actions"][0]["kind"] == "metadata_path"


@pytest.mark.parametrize("tamper", ["id", "extra", "sibling", "scope", "position"])
def test_cannot_override_recomputed_target_or_change_other_fields(monkeypatch, tamper):
    h = [_batch(_log(), _request(8, "{}", name="other"))]
    draft = dispatch_draft.prepare(h, static_checks=True)
    first, peer = draft.message["tool_calls"]
    if tamper == "id":
        first["id"] = "new"
    if tamper == "extra":
        draft.message["new"] = True
    if tamper == "sibling":
        peer["function"]["arguments"] += " "
    if tamper == "scope":
        first["function"]["arguments"] = json.dumps({**FIXED, "namespace": "other"})
    if tamper == "position":
        draft = dispatch_draft.Draft("ready", (2,), draft.message)
    monkeypatch.setattr(dispatch_draft, "prepare", lambda *a, **kw: draft)
    result = drift_repair.inspect(h, compacted=False)
    if tamper == "scope":
        assert result["actions"][0]["check"] == "held"
    else:
        assert result == {"state": "invalid"}


@pytest.mark.parametrize("positions", [(True,), (0,), (1, 1), (3,), (2,), (), (1, 2)])
def test_declared_positions_must_match_exactly_the_actual_changes(positions):
    h = [_batch(_log(), _request(8, "{}", name="other"))]
    draft = dispatch_draft.prepare(h, static_checks=True)
    with pytest.raises(ValueError):
        drift_repair._preview_positions(h[-1], dispatch_draft.Draft("ready", positions, draft.message))


def test_unchanged_alert_is_allowed_but_not_counted_as_a_second_correction():
    result = _inspect([_batch(_request(1), _log())])
    assert [r["check"] for r in result["actions"]] == ["review", "quotes"]


def test_explicit_moving_window_is_separate():
    raw = json.dumps({**FIXED, "start_time": "-300", "end_time": "null", "filter": None})
    result = _inspect([_batch(_log(raw))])
    assert not result["previews"]
    assert result["actions"][0]["check"] == "confirm_window"


def test_invalid_or_signed_or_completed_prefix_never_counts_as_a_quiet_batch():
    msg = _batch(_log())
    assert drift_repair.inspect([msg], compacted=True) == {"state": "invalid"}
    for h in (
        [],
        None,
        [None],
        [{**msg, "approval_token": "private"}],
        [{"role": "assistant", "content": "x"}],
    ):
        assert drift_repair.inspect(h, compacted=False) == {"state": "invalid"}
