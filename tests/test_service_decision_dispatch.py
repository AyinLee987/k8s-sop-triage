"""Exercise fixed synthetic controls in memory, with no interpreter, API or cluster."""

import json
from collections import Counter
from types import SimpleNamespace

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_targets_controls import _synthetic

from scripts import service_decision_dispatch as task


@pytest.fixture
def dispatch(monkeypatch):
    calls = []

    def reply(folder, template, name, kind, pages, params):
        assert params == task.controls._fixed(name, kind)
        return _synthetic(name, kind, pages)[2]["result"]["data"]

    def invoke(api, fixed, reply_for, *, history, call_id):
        prior = tuple(c["tool_call_id"] for c in history)
        assert call_id not in prior
        assert all(c["result"]["params"] != fixed for c in history)
        data = json.loads(reply_for(fixed))
        req, reply, receipt = _exchange(fixed, data, call_id)
        calls.append(
            (
                call_id,
                prior,
                len(req["tool_calls"][0]["function"]["arguments"].encode()),
                len(reply["content"].encode()),
            )
        )
        return req["tool_calls"][0], reply, receipt

    monkeypatch.setattr(task.controls, "_reply", reply)
    monkeypatch.setattr(task.controls.paged, "dispatch", invoke)
    api = SimpleNamespace(counts=SimpleNamespace(errors=0, backend_calls=0))
    return api, calls


def test_matrix_counts_actual_dispatches_separately_from_repeat_estimates(dispatch, monkeypatch):
    api, calls = dispatch
    orders = Counter()
    link = task.service_decision.link

    def observe(messages, service, extra, *, budget):
        if len(extra) == 3:
            assert not messages and budget == 2
            orders[tuple(reply["tool_call_id"] for reply in extra[1:])] += 1
        return link(messages, service, extra, budget=budget)

    monkeypatch.setattr(task.service_decision, "link", observe)
    report = task.experiment(api, None, None)
    assert orders == {("service", "slice"): 20, ("slice", "service"): 20}
    summary = report["summary"]
    assert (summary["configurations"], summary["prefixes"]) == (20, 4)
    assert summary["dispatches"] == len(calls) == 180
    assert summary["seed_calls"] == 40 and summary["page_reads"] == 184
    assert Counter((s, p) for s, p, _, _ in calls) == {
        ("service", ()): 60,
        ("slice", ()): 40,
        ("service", ("slice",)): 40,
        ("slice", ("service",)): 40,
    }
    budgets = summary["by_budget"]
    for i in range(3):
        options = budgets[str(i)]
        planned = options["planned"]
        assert planned == options["deduplicated_estimate"]
        assert planned["cases"] == 80 == planned["matched"] + planned["differences"] + planned["review"]
        assert planned["additional_calls"] == (0, 60, 80)[i] and planned["repeat_calls"] == 0
        assert planned["page_reads"] == (0, 61, 82)[i]
        assert planned["new_matched"] == (0, 24, 36)[i]
        assert planned["new_differences"] == (0, 12, 16)[i]
        assert planned["new_selector_difference"] == (0, 2, 2)[i]
        assert planned["new_service_port_difference"] == (0, 2, 2)[i]
        assert planned["new_slice_port_difference"] == (0, 8, 12)[i]
        assert planned["review"] == (60, 24, 8)[i]
        fixed = options["fixed_estimate"]
        assert fixed["additional_calls"] == 80 * i and fixed["repeat_calls"] == 40 * i
        assert fixed["new_matched"] == (0, 12, 36)[i]
        assert fixed["new_differences"] == (0, 8, 16)[i]
        assert fixed["review"] == (60, 40, 8)[i]
    # Nine calls per scenario, including two independent seeds. Arguments
    # and visible reply lengths exclude all internal receipts and fixtures.
    extra = [call for i, call in enumerate(calls) if i % 9 >= 2]
    for field, index in (("arguments_bytes", 2), ("reply_bytes", 3)):
        n = sum(c[index] for c in extra)
        assert n == sum(row["planned"][field] for row in budgets.values()) > 0
    assert budgets["2"]["planned"]["extra_bytes"] * 2 == budgets["2"]["fixed_estimate"]["extra_bytes"]
    text = json.dumps(report)
    for private in ("192.0.2.", "jq_expr", "field_selector", "addresses", "protocol", "tool_call_id"):
        assert private not in text


def test_wrong_selector_and_cross_slice_port_are_not_complete_matches(dispatch):
    checks = task.experiment(dispatch[0], None, None)["checks"]
    assert len(checks) == 240
    for case in checks:
        start = case["prefix"]
        missing = {"none": ["service", "slice"], "service": ["slice"], "slice": ["service"], "both": []}[start]
        assert case["selected"] == missing[: case["budget"]]
        if case["budget"] == 2:
            assert (
                case["after"]
                == {
                    "aligned": "matched",
                    "selector": "selector_difference",
                    "service_target": "service_port_difference",
                    "unknown_ready": "review",
                    "missing_name": "review",
                    "public_port": "slice_port_difference",
                    "split": "slice_port_difference",
                    "other_slice": "slice_port_difference",
                    "second_page": "slice_port_difference",
                }[case["scenario"]]
            )


@pytest.mark.parametrize("fault", ["basis", "selector", "ready", "evidence", "mutation", "unverified"])
def test_corrupt_observations_abort_the_experiment(dispatch, monkeypatch, fault):
    link = task.service_decision.link

    def wrong(history, name, extra, *, budget):
        result = link(history, name, extra, budget=budget)
        if len(extra) == 3:
            if fault == "basis":
                result["slice_basis"] = 1
            elif fault == "selector":
                result["selector"] = "different"
            elif fault == "ready":
                result["target_ready"] = True
            elif fault == "evidence":
                result["evidence"]["service"][0]["visible_from"] = 1
            elif fault == "mutation":
                extra[1]["content"] += " "
            else:
                result["unverified"] = ["slice"]
        return result

    monkeypatch.setattr(task.service_decision, "link", wrong)
    with pytest.raises(ValueError):
        task.experiment(dispatch[0], None, None)


def test_a_changed_draft_never_reaches_the_query_dispatcher(dispatch, monkeypatch):
    preview = task.service_decision.preview

    def wrong(*a, **kw):
        plan = preview(*a, **kw)
        if plan.queries:
            plan.queries[0]["arguments"]["field_selector"] = None
        return plan

    monkeypatch.setattr(task.service_decision, "preview", wrong)
    with pytest.raises(ValueError):
        task.experiment(dispatch[0], None, None)
    assert len(dispatch[1]) == 2


@pytest.mark.parametrize("damage", ["receipt", "history", "visible"])
def test_dispatch_must_retain_its_prior_receipt_and_all_visible_rows(dispatch, monkeypatch, damage):
    invoke = task.controls.paged.dispatch

    def damaged(api, fixed, output, *, history, call_id):
        req, reply, saved = invoke(api, fixed, output, history=history, call_id=call_id)
        if damage == "receipt":
            saved["result"]["data"] += " "
        elif damage == "history":
            history.append(saved)
        else:
            data = json.loads(saved["result"]["data"])
            data["results"][0]["ports"][0]["name"] = "other"
            request, reply, saved = _exchange(fixed, data, call_id)
            req = request["tool_calls"][0]
        return req, reply, saved

    monkeypatch.setattr(task.controls.paged, "dispatch", damaged)
    with pytest.raises(ValueError):
        task.experiment(dispatch[0], None, None)


def test_cli_emits_no_private_failure_and_refuses_overwrite(monkeypatch, tmp_path, capsys):
    args = ["--source", "unused", "--jq", "unused", "--out"]
    out = tmp_path / "summary.json"
    out.write_bytes(b"keep")
    monkeypatch.setattr(task, "reproduce", lambda *args: pytest.fail("unexpected read"))
    with pytest.raises(SystemExit):
        task.main([*args, str(out)])
    assert out.read_bytes() == b"keep"

    def failure(*args):
        raise ValueError("private")

    monkeypatch.setattr(task, "reproduce", failure)
    fresh = tmp_path / "fresh.json"
    with pytest.raises(SystemExit):
        task.main([*args, str(fresh)])
    assert not fresh.exists() and "private" not in capsys.readouterr().err
