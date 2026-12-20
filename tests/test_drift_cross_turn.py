"""Synthetic sensitivity checks. Neither the archive nor calls are executed."""

from copy import deepcopy

import pytest
from test_decision_log_time import _END, _time
from test_drift_first_log_budget import _history
from test_drift_prefix_logs import _later
from test_endpoint_query import BAD_IP, IP, query
from test_incident_drift_evidence import _history as incident

from scripts import drift_cross_turn as cross
from triage import decision_drift


def examine(h):
    before = deepcopy(h)
    result = cross.sensitivity(h, decision_drift.verified_actions(decision_drift.locate(h, compacted=False)))
    assert h == before
    return result


def test_same_bad_argument_with_and_without_the_transferable_error():
    h = _history([_later()], [_time(), _time()], [_later()], [_time({**_END, "pod_name": "frontend-other"})])
    h[5:7] = reversed(h[5:7])
    counts = examine(h)
    assert counts["uses_prior"] == counts["isolated_reference_only"] == counts["with_same"] == 1
    assert counts["without_reference_only"] == counts["cites_other_flagged_action"] == 1
    assert counts["same_in_isolation"] == 2


def test_reply_necessary_for_the_same_request_when_the_first_batch_is_hidden():
    h = _history([query(IP, err=BAD_IP)], [_later()], [query(IP, err=BAD_IP)])
    counts = examine(h)
    assert counts["first_turn"] == counts["uses_prior"] == counts["isolated_wait_for_reply"] == 1
    assert counts["without_wait_for_reply"] == counts["restored_by_prior_batches"] == 1
    assert counts["absent_without_prior_batches"] == 0


def test_supplying_a_future_turn_or_dropping_the_target_is_not_a_control():
    h = _history([_time()], [_time()])
    for keep in ({1, 2}, {2}, set()):
        with pytest.raises(ValueError):
            cross._positions(h, 1, keep)


def test_coverage_matches_coordinates_even_if_the_same_error_is_seen_again():
    row, kinds = cross.compare(incident([_time()], [_time()]))
    assert row["shown"] == row["missing"] == row["later"] == 1
    assert kinds == {"literal_log_time": 1}
