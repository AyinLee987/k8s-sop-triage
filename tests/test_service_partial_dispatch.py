"""Fixed in-memory projection responses. Never read a saved expression or execute jq."""

import json
from collections import Counter
from types import SimpleNamespace

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_targets_controls import _synthetic

from scripts import service_partial_dispatch as task


@pytest.fixture
def harness(monkeypatch):
    calls = []

    def reply(folder, template, params, url, pages):
        kind = params["kind"]
        name = (params["field_selector"] or params["label_selector"]).split("=")[1]
        assert url == task.controls._path(name, kind)
        data = json.loads(_synthetic(name, kind, pages)[2]["result"]["data"])
        if "ports:" not in params["jq_expr"]:
            del data["results"][0]["ports"]
        return json.dumps(data)

    def dispatch(api, fixed, reply_for, *, history, call_id, omit_null_selectors=False):
        assert all(h["result"]["params"] != fixed and h["tool_call_id"] != call_id for h in history)
        data = json.loads(reply_for(task.controls.queries._compact(fixed)))
        if omit_null_selectors:
            assert not history
            fixed = task.controls.queries._compact(fixed)
        request, reply, receipt = _exchange(fixed, data, call_id)
        req = request["tool_calls"][0]
        calls.append(
            (
                call_id,
                tuple(h["tool_call_id"] for h in history),
                fixed,
                len(req["function"]["arguments"].encode()),
                len(reply["content"].encode()),
            )
        )
        return req, reply, receipt

    monkeypatch.setattr(task.controls.paged, "reply", reply)
    monkeypatch.setattr(task.controls.paged, "dispatch", dispatch)
    return SimpleNamespace(counts=SimpleNamespace(errors=0, backend_calls=0)), calls


def test_both_control_orders_and_actual_dispatch_bytes_are_accounted_separately(harness):
    api, calls = harness
    report = task.experiment(api, None, None)
    summary = report["summary"]
    assert summary["services"] == 12 and summary["prefixes"] == 6
    assert len(calls) == summary["dispatches"] == 144
    assert summary["initial_calls"] == 48 and summary["followup_calls"] == 96
    by_side = Counter((cid, history) for cid, history, *_ in calls)
    assert by_side == {
        ("initial-service", ()): 24,
        ("initial-slice", ()): 24,
        ("service", ("initial-service",)): 12,
        ("service", ("initial-slice",)): 24,
        ("slice", ("initial-service",)): 24,
        ("slice", ("initial-slice",)): 12,
        ("service", ("initial-service", "initial-slice")): 12,
        ("slice", ("initial-service", "initial-slice")): 12,
    }
    physical = [c for c in calls if c[1]]
    by_budget = summary["by_budget"]
    assert by_budget["2"]["planned"]["arguments_bytes"] == sum(c[3] for c in physical)
    assert by_budget["2"]["planned"]["reply_bytes"] == sum(c[4] for c in physical)
    for budget, solved, actual, baseline, repeated in (("1", 48, 72, 72, 24), ("2", 72, 96, 144, 48)):
        rows = by_budget[budget]
        assert rows["planned"]["additional_calls"] == actual
        assert rows["planned"]["matched"] == solved
        assert rows["planned"]["review"] == 72 - solved
        assert rows["planned"]["repeated_complete_side"] == 0
        for strategy in ("service_first_estimate", "slice_first_estimate"):
            assert rows[strategy]["additional_calls"] == baseline
            assert rows[strategy]["repeated_complete_side"] == repeated
            assert rows[strategy]["matched"] == (24 if budget == "1" else 72)
        for row in rows.values():
            assert row["cases"] == row["matched"] + row["review"] == 72
            assert row["extra_bytes"] == row["reply_bytes"] + row["arguments_bytes"] > 0
    assert (
        by_budget["2"]["planned"]["extra_bytes"] * 3
        == by_budget["2"]["service_first_estimate"]["extra_bytes"] * 2
    )
    for key in ("192.0.2.", "addresses", "jq_expr", "tool_call", "metadata", "protocol"):
        assert key not in json.dumps(report)


def test_projection_completeness_is_required_to_skip_a_side(harness):
    api, calls = harness
    report = task.experiment(api, None, None)
    first = {fixed["jq_expr"] for _, prior, fixed, *_ in calls if not prior}
    follow = {fixed["jq_expr"] for _, prior, fixed, *_ in calls if prior}
    assert len(first) == 4 and follow == set(task.controls._EXPRESSIONS.values()) and not first & follow
    assert any("ports:.spec.ports" in expr for expr in first)
    assert any("ports:.ports" in expr for expr in first)
    for name, profile in report["profiles"].items():
        incomplete = name in ("service_partial", "slice_partial")
        assert profile["1"]["planned"]["matched"] == (0 if incomplete else 12)
        assert profile["2"]["planned"]["matched"] == 12
        assert profile["2"]["planned"]["additional_calls"] == (24 if incomplete else 12)
    assert report["cohorts"]["single"]["1"]["planned"]["matched"] == 24
    assert report["cohorts"]["paired"]["1"]["planned"]["matched"] == 24
    for order in task._CONTROLS:
        assert report["cohorts"]["single"]["1"][order]["matched"] == 12
        assert report["cohorts"]["paired"]["1"][order]["matched"] == 12


@pytest.mark.parametrize("key", list(task._FIELDS))
def test_conflicting_or_unrequested_initial_fields_abort_before_a_plan(harness, monkeypatch, key):
    api, calls = harness
    reply = task.controls.paged.reply

    def wrong(*args):
        data = json.loads(reply(*args))
        row = data["results"][0]
        if "ports" in row:
            row["ports"][0]["port"] += 1
        else:
            row["ports"] = []
        return json.dumps(data)

    monkeypatch.setattr(task.controls.paged, "reply", wrong)
    with pytest.raises(ValueError):
        task._initial(api, None, None, "cartservice", key, task.controls._fixtures("cartservice", "aligned"))
    assert len(calls) == 1


@pytest.mark.parametrize("damage", ["mutation", "ready", "repeat", "arguments", "basis"])
def test_drift_in_the_plan_or_followup_cannot_inflate_coverage(harness, monkeypatch, damage):
    preview = task.service_decision.preview
    link = task.service_decision.link

    def wrong_preview(messages, *args, **kwargs):
        plan = preview(messages, *args, **kwargs)
        if damage == "mutation":
            messages[1]["content"] += " "
        if damage == "arguments":
            plan.queries[0]["arguments"]["namespace"] = "other"
        if damage == "repeat":
            plan.summary["selected"] = ["service"]
        return plan

    def wrong_link(*args, **kwargs):
        view = link(*args, **kwargs)
        if damage == "ready":
            view["target_ready"] = True
        if damage == "basis":
            view["slice_basis"] = 1
        return view

    monkeypatch.setattr(task.service_decision, "preview", wrong_preview)
    monkeypatch.setattr(task.service_decision, "link", wrong_link)
    with pytest.raises(ValueError):
        task.experiment(harness[0], None, None)


def test_cli_refuses_overwrite_and_redacts_failures(tmp_path, monkeypatch, capsys):
    out = tmp_path / "summary.json"
    args = ["--source", "unused", "--jq", "unused", "--out"]
    out.write_bytes(b"keep")
    monkeypatch.setattr(task, "reproduce", lambda *a: pytest.fail("unexpected dispatch"))
    with pytest.raises(SystemExit):
        task.main([*args, str(out)])
    assert out.read_bytes() == b"keep"

    def fail(*a, **kw):
        raise ValueError("private")

    fresh = tmp_path / "fresh.json"
    monkeypatch.setattr(task, "reproduce", fail)
    with pytest.raises(SystemExit):
        task.main([*args, str(fresh)])
    assert not fresh.exists() and "private" not in capsys.readouterr().err


def test_omitted_selectors_do_not_change_missing_port_decisions_or_later_queries(harness):
    api, calls = harness
    baseline = task.experiment(api, None, None)
    expected = [(cid, history, params) for cid, history, params, *_ in calls if history]
    calls.clear()
    compact = task.experiment(api, None, None, omit_null_selectors=True)
    assert compact["summary"].pop("omitted_null_selectors") is True
    assert baseline == compact
    assert all(None not in params.values() for _, prior, params, *_ in calls if not prior)
    assert [(cid, history, params) for cid, history, params, *_ in calls if history] == expected
    assert len(expected) == 96 and len(calls) == 144


def test_omit_selector_flag_is_explicit_and_reproducible(tmp_path, monkeypatch):
    seen = []

    def reproduce(source, jq, *, omit_null_selectors):
        seen.append(omit_null_selectors)
        return {"summary": {"synthetic": True}}

    monkeypatch.setattr(task, "reproduce", reproduce)
    for index, options in enumerate(([], ["--omit-null-selectors"])):
        out = tmp_path / f"run-{index}.json"
        task.main(["--source", "none", "--jq", "none", "--out", str(out), *options])
        assert json.loads(out.read_bytes())["summary"]["synthetic"]
    assert seen == [False, True]
