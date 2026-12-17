"""One first change per investigation, never infer what its continuation would contain."""

import json
from copy import deepcopy

import pytest
from test_cart_slice_draft import _logs
from test_dispatch_draft_mixed import _mixed
from test_dispatch_review_mixed import _other
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_arguments import FIXED, broken
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import dispatch_budget as script
from scripts.cart_slice_dispatch import _batch
from triage import dispatch_budget as budget


def _quote():
    messages = _prefix([result(params=FIXED)])
    messages[-1]["tool_calls"][0]["function"]["arguments"] = broken()
    return messages


@pytest.mark.parametrize(
    "kind,position,make",
    [
        ("quote_log", 1, _quote),
        ("table_fields", 2, lambda: _prefix([_service()], [_other(), _reduced()])),
        ("address_field", 1, lambda: _prefix([_bad()], [query(SECOND)])),
        ("caller_ports", 2, lambda: [*_logs(), _batch("shippingservice", False, False)]),
    ],
)
def test_each_change_is_an_observation_only(kind, position, make):
    messages = make()
    old = deepcopy(messages)
    row = budget.observe(messages)
    assert row.kind == kind and row.position == position and row.sibling_notices == 0
    assert row.accepts("caller") == (kind == "caller_ports")
    assert row.accepts("fields") == (kind != "quote_log")
    assert row.accepts("all", isolated=True)
    assert old == messages and "arguments" not in repr(row) and "private" not in repr(row)


def test_same_batch_warning_is_separate_from_position():
    event = budget.observe(_prefix([_service()], [result(params=CONFLICT), _reduced()]))
    assert event.position == 2 and event.sibling_notices == 1
    for key in ("fields", "all"):
        assert event.accepts(key) and not event.accepts(key, isolated=True)


def test_multiple_ready_edits_are_held_even_with_a_narrow_policy():
    messages, _ = _mixed()
    event = budget.observe(messages)
    assert event.state == "multiple" and event.kind is None
    assert all(not event.accepts(key) for key in budget.POLICIES)


def test_first_hit_does_not_consume_the_rest_of_the_investigation():
    early = budget.Opportunity("candidate", 8, 2, "quote_log")
    late = budget.Opportunity("candidate", 23, 2, "address_field")

    def events():
        yield early
        yield late
        pytest.fail("used a future reply")

    assert budget.first(events(), "all") is early
    assert budget.first(events(), "fields") is late
    assert not budget.first([early, late], "caller")
    with pytest.raises(ValueError):
        budget.first([budget.Opportunity("invalid"), late], "fields")


def test_two_repetitions_are_two_runs_of_one_case():
    rows = [
        budget.Opportunity("candidate", 1, 1, "caller_ports"),
        budget.Opportunity("none", 2),
        budget.Opportunity("empty", 3),
    ]
    counts = script._tally([("FL06-r1", rows), ("FL06-r3", rows)], "caller", False)
    assert counts["runs"] == 2 and counts["cases"] == 1
    assert counts["excluded_later_batches"] == 2
    assert counts["by_kind"] == {"caller_ports": 2}


def test_scan_uses_only_prior_history_without_pending_cache(monkeypatch):
    messages = _raw([_service()], [_reduced()])["messages"]
    for msg in messages:
        msg["token_count"] = 2
    before = deepcopy(messages)
    original = budget.observe

    def observe(prefix):
        assert "token_count" not in prefix[-1] and prefix[-1]["role"] == "assistant"
        assert prefix[:-1] == before[: len(prefix) - 1]
        return original(prefix)

    monkeypatch.setattr(budget, "observe", observe)
    assert [r.state for r in script.scan(messages)] == ["none", "candidate", "empty"]
    assert before == messages


@pytest.mark.parametrize("change", ("no_tail", "second_tail", "pause", "no_events"))
def test_scan_rejects_partial_or_ambiguous_history(change):
    messages = _raw([_service()], [_reduced()])["messages"]
    if change == "no_tail":
        messages.pop()
    if change == "second_tail":
        messages.append(messages[-1])
    if change == "pause":
        messages[2]["pending_frontend"] = False
    if change == "no_events":
        messages = []
    with pytest.raises(ValueError):
        script.scan(messages)


@pytest.mark.parametrize("change", ("ok", "missing", "renamed", "extra", "exception"))
def test_cli_has_only_fixed_labels_and_no_raw_payload(change, monkeypatch, capsys):
    def inputs(args):
        assert not args.stdin and args.run is None
        if change == "exception":
            raise ValueError("private-data")
        if change == "missing":
            return
        yield (
            ("private-input" if change == "renamed" else "FL02-r1"),
            _raw([_service()], [_reduced()])["messages"],
        )
        if change == "extra":
            yield "private-input", []

    monkeypatch.setattr(script.dispatch_review, "_inputs", inputs)
    monkeypatch.setattr(script.trajectory_cost, "FILES", ("FL02-r1.json",))
    if change == "ok":
        script.main([])
        output = capsys.readouterr().out
        assert "private" not in output and "arguments" not in output and "tool_calls" not in output
        assert json.loads(output)["policies"]["fields"]["runs"] == 1
    else:
        with pytest.raises(SystemExit) as stop:
            script.main([])
        output = capsys.readouterr()
        assert stop.value.code == 2 and not output.out and "private" not in output.err
