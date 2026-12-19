"""Standalone first-comparable links need no SDK, previous packet or client-supplied finding."""

import io
import json
from copy import deepcopy

import pytest
from test_decision_log_time import _END, _time
from test_decision_stream import _BAD
from test_drift_first_verified import _example
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_prefix_logs import _later
from test_drift_proposal_matches import _fixed, _log
from test_drift_step_stream import _line, _serve
from test_endpoint_query import BAD_IP, IP, query
from test_table_columns import _service
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw

from scripts import decision_stream
from triage import drift_prompt, drift_scope_changes


def _linked(*items):
    out = io.BytesIO()
    assert (
        decision_stream.serve(io.BytesIO(b"\n".join(items)), out, verified_step="with-links", limit=100000)
        == 0
    )
    raw = out.getvalue()
    assert not any(
        term in raw
        for term in (
            b"private",
            b"reasoning_content",
            b"7654321",
            b"metadata.",
            b'"arguments"',
            b"boutique",
            b"tool_call_id",
        )
    )
    results = [json.loads(s) for s in raw.splitlines()]
    assert [row["sequence"] for row in results] == list(range(1, len(items) + 1))
    return [r["review"] for r in results]


def _sample():
    return _raw([_origin()], [_page([_ROW], ".items[]|{n:.metadata.name,revision:.metadata.uid}")])[
        "messages"
    ]


def test_first_submission_can_be_the_later_draft_and_another_investigation_does_not_inherit_it():
    h = _sample()
    cut = h[:5]
    cut[-1]["reasoning_content"] = "private"
    other = _log([_fixed()], [_fixed()])
    inputs = [
        _line(cut, "tools"),
        _line(other[:3], "tools"),
        _line(other[:5], "tools"),
        _line(other[:7], "tools"),
        _line(cut, "tools"),
    ]
    linked = _linked(*inputs)
    assert linked[0] == linked[4] and linked[1]["links"] == linked[3]["links"] == []
    assert linked[2]["links"][0]["current"]["candidate"] == "exact"
    [first] = linked[0]["links"]
    assert first["source"]["issued"] == 1 and first["current"]["issued"] == 2
    assert first["current"]["revision_request"]["target"] == "not_projected"
    assert "没有选取" in first["note"]
    for review in linked:
        del review["links"]
    assert linked == _serve(*inputs)


def test_all_first_ties_retained_with_reverse_replies():
    source = _time({**_END, "start_time": "-300", "limit": 2})
    second = _time({**_END, "start_time": "-600", "limit": 2})
    h = _raw([source, second], [_later(limit=5)])["messages"][:6]
    before = deepcopy(h)
    [row] = _linked(_line(h, "tools"))
    assert [(link["source"]["issued"], link["current"]["issued"]) for link in row["links"]] == [
        (1, 3),
        (2, 3),
    ]
    assert h == before
    h[3:5] = reversed(h[3:5])
    assert _linked(_line(h, "tools")) == [row]


def test_invalid_line_and_future_or_incomplete_history_never_supply_evidence():
    h = _sample()
    bad = [
        b"{}",
        _line(h[:5], "replies"),
        _line(h[:5], "tools", compacted=True),
        _line(h[:5], "tools", first_verified=[]),
        _line(h[:6], "tools"),
        _line(h[:3] + h[4:5], "tools"),
        _line(h[:5], "tools", links=[]),
    ]
    *errors, row = _linked(*bad, _line(h[:5], "tools"))
    assert errors == [_BAD] * len(bad) and len(row["links"]) == 1


def test_empty_phase_and_completed_reports_unchanged():
    h = _example()["messages"]
    lines = (_line(h[:-1], "replies"), _line(h, "answer"))
    assert _linked(*lines) == _serve(*lines)


@pytest.mark.parametrize("value", [None, 1, "yes", [], True])
def test_invalid_modes_never_allow_unverified_combinations(value):
    with pytest.raises(ValueError):
        decision_stream.serve(
            io.BytesIO(),
            io.BytesIO(),
            limit=20,
            verified_step=value,
            verified_batch="current" if value is True else None,
        )
    if value is not True:
        with pytest.raises(ValueError):
            drift_prompt.verified_step(_sample()[:5], phase="tools", compacted=False, with_links=value)


def test_filter_retains_service_omissions_and_potential_address_inputs():
    h = _raw([_service()], [_reduced()])["messages"][:5]
    [result] = _linked(_line(h, "tools"))
    assert "服务端口" in result["links"][0]["note"]
    endpoint = _raw([query(IP, err=BAD_IP)], [query(IP)])["messages"][:5]
    assert drift_scope_changes._possible(endpoint)


def test_repeated_supported_log_and_unrelated_target_skip_replay(monkeypatch):
    def fail(*a):
        pytest.fail("no earlier candidate can link")

    monkeypatch.setattr(drift_prompt, "_first_prior", fail)
    good = _raw([_fixed()], [_fixed()])["messages"][:5]
    other = _raw([_service()], [_fixed()])["messages"][:5]
    a, b = _linked(_line(good, "tools"), _line(other, "tools"))
    assert a["links"] == b["links"] == []
