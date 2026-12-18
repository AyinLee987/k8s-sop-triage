"""The last completed batch can be reviewed without extending the conversation."""

from copy import deepcopy
from io import BytesIO

import pytest
from test_decision_correction import _feed
from test_decision_observer import _new
from test_log_handoff_pages import empty, page
from test_log_selection_observer import _history
from test_monitor_scope_cli import _child, _line

from scripts import decision_stream
from triage import holmes_io, log_selection


def test_review_before_next_choice_does_not_carry_the_prior_batch_forward():
    data = _history(("success", page()), ("no_data", empty()), batch=1)
    guard = _new()
    assert guard.log_exclusions(data[:2], compacted=False) is None
    assert not _feed(guard, [], data[0])[0]
    before = deepcopy(vars(guard))
    expected = log_selection.inspect(data[:2])
    assert expected["notices"][0]["excluded"] == 8
    note = guard.log_exclusions(data[:2], compacted=False)
    assert note == expected
    note["notices"].clear()
    assert guard.log_exclusions(data[:2], compacted=False) == expected
    assert guard.log_exclusions(data[:2], compacted=True) is None
    assert guard.log_exclusions(data[:2], compacted=None) is None
    assert guard.log_exclusions(data, compacted=False) is None
    assert vars(guard) == before
    assert not _feed(guard, data[:2], data[2])[0]
    assert guard.log_exclusions(data, compacted=False) is None


def test_guard_does_not_accept_a_different_request_or_leak_exceptions(monkeypatch):
    data = _history(("no_data", empty(10, 6, 4)))
    guard = _new()
    assert not _feed(guard, [], data[0])[0]
    assert guard.log_exclusions(data, compacted=False)["notices"]
    altered = _history(("no_data", empty(10, 6, 4, filter="elsewhere")))
    assert log_selection.inspect(altered)["notices"]
    assert guard.log_exclusions(altered, compacted=False) is None
    monkeypatch.setattr(log_selection, "inspect", lambda _: 1 / 0)
    assert guard.log_exclusions(data, compacted=False) is None


def test_json_lines_keep_failed_siblings_and_later_replies_separate(tmp_path):
    data = _history(("success", page()), ("no_data", empty(10, 6, 4)), batch=2)
    cases = [data[:2], data, _history(("success", page(excluded=0))), data]
    out = _child(tmp_path, ["--jsonl", "--log-selection"], b"".join(map(_line, cases)))
    assert out.returncode == 0 and not out.stderr
    packets = [holmes_io.parse_object(line) for line in out.stdout.splitlines()]
    assert packets == [
        {"sequence": i, "review": log_selection.inspect(case)}
        for i, case in enumerate(cases, 1)
    ]
    assert [len(p["review"].get("notices", ())) for p in packets] == [0, 2, 0, 2]
    for field in (b"metadata", b"private", b"boutique", b"arguments", b"tool_call_id"):
        assert field not in out.stdout


@pytest.mark.parametrize(
    "flag",
    ["--monitor-scope", "--paired-issues", "--address-states", "--static-checks"],
)
def test_other_protocols_do_not_silently_change_behavior(tmp_path, flag):
    out = _child(tmp_path, ["--jsonl", flag, "--log-selection"], b"[]\n")
    assert out.returncode == 2 and not out.stdout


def test_reject_nonboolean_transport_flags():
    with pytest.raises(ValueError):
        decision_stream.serve(BytesIO(), BytesIO(), limit=8192, log_selection=1)
