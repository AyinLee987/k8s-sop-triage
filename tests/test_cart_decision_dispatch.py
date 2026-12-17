"""In-memory substitutes for the synthetic dispatch experiment. No external data."""

import json
import re
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_cart_exclusion_repro import _parse
from test_cart_exclusion_retry import close_window
from test_cart_retry_dispatch import api
from test_log_funnel import POD, page

from scripts import cart_decision_dispatch as task


def _filter(rows, params):
    # Only compile the test's own synthetic, freshly generated patterns.
    values = params.model_dump()
    include = re.compile(values["filter"], re.IGNORECASE)
    exclude = re.compile(values["exclude_filter"], re.IGNORECASE) if values["exclude_filter"] else None
    kept = [r for r in rows if include.search(r.content)]
    shown = [r for r in kept if not exclude or not exclude.search(r.content)]
    return shown, len(shown), False, False, len(rows) - len(kept), len(kept) - len(shown)


def _metadata(**kw):
    args = kw["params"].model_dump()
    n = len(kw["filtered_logs"])
    params, text = page(
        total=kw["total_count"],
        matched=kw["total_count"] - kw["removed_by_include_filter"],
        excluded=kw["removed_by_exclude_filter"],
        available=n,
        include=args["filter"],
        exclude=args["exclude_filter"],
        limit=args["limit"],
        window=False,
    )
    params, text = close_window(params, text, args["start_time"], args["end_time"], "2025-01-01T00:00:17Z")
    assert params == args
    return text.splitlines()[n:]


@pytest.fixture
def logs(monkeypatch):
    monkeypatch.setattr(task.pages, "_NOISE", 4)
    monkeypatch.setattr(task.pages, "_POD", POD)
    monkeypatch.setattr(task.pages, "_ARGS", {**task.pages._ARGS, "pod_name": POD})
    monkeypatch.setattr(task.retained, "_parse", _parse)
    return SimpleNamespace(
        FetchPodLogsParams=lambda **args: SimpleNamespace(model_dump=lambda: args),
        filter_logs=_filter,
        format_logs=lambda logs, **kw: "\n".join(r.content for r in logs),
        add_metadata=_metadata,
    )


def _boundary(damage=""):
    boundary, runner = api(damage)
    boundary.counts = SimpleNamespace(errors=0, backend_calls=0)
    return boundary, runner


def test_one_untagged_entry_and_three_isolated_branches_per_world(logs, monkeypatch):
    boundary, runner = _boundary()
    calls = []
    invoke = runner.invoke
    preview = task.cart_decision.preview

    def observed(request, history, trace_span):
        before = deepcopy(history)
        call = invoke(request, history, trace_span)
        assert history == before
        calls.append((request, before, call.to_client_dict(), call.to_llm_message()))
        return call

    def checked(history, *, budget):
        assert budget == 1 and len(history) == 2
        assert task.cart_feedback.KEY not in json.dumps(history)
        assert history[1] == calls[-1 - (len(calls) - 1) % 4][3]
        assert "rpc error: code" not in history[1]["content"]
        return preview(history, budget=budget)

    # Rebind the fake dispatcher method so the production code sees its tool executor.
    monkeypatch.setattr(type(runner), "invoke", lambda self, *args, **kw: observed(*args, **kw))
    boundary.invoke = runner.invoke
    monkeypatch.setattr(task.cart_decision, "preview", checked)
    report = task.experiment(boundary, logs)
    assert runner.ids == ["entry", "followup", "followup", "followup"] * 6
    assert runner.backend.fetch_pod_logs is None
    assert len(calls) == report["summary"]["dispatches"] == 24
    assert report["summary"]["same_initial_response"] == 6
    for i, case in enumerate(task.capture._SOURCES):
        req, previous, receipt, reply = calls[4 * i]
        assert not previous and reply == calls[0][3]
        initial = json.loads(req.function.arguments)
        for j, strategy in enumerate(("decision", "narrow", "open"), 1):
            q, history, _, message = calls[4 * i + j]
            assert history == [receipt]
            args = json.loads(q.function.arguments)
            assert args == {**initial, "filter": args["filter"], "exclude_filter": args["exclude_filter"]}
            assert args["limit"] == 60
            if strategy == "decision":
                assert args["filter"] != initial["filter"] and args["exclude_filter"] is None
            else:
                assert args["filter"] == initial["filter"]
                assert args["exclude_filter"] == (r"\bping\b|health" if strategy == "narrow" else None)
            stats = report["cases"][case][strategy]
            assert stats["arguments_bytes"] == len(q.function.arguments.encode())
            assert stats["reply_bytes"] == len(message["content"].encode()) > len(message["content"])
            assert stats["extra_bytes"] == stats["reply_bytes"] + stats["arguments_bytes"]
            assert not stats["pending"] and sum(stats[k] for k in task._STATES) == 9
    text = json.dumps(report)
    for private in (POD, "synthetic-", "example-", "request complete", "http.req", "rpc error", "tool_call"):
        assert private not in text


def test_field_matching_recovers_both_residual_cases_and_withholds_conflicts(logs):
    report = task.experiment(_boundary()[0], logs)
    for case, results in report["cases"].items():
        for arm, row in results.items():
            conflict = case == "conflict"
            missing = case == "probes" or (arm == "narrow" and case.endswith("_in_description"))
            assert row["conflict"] == 9 * conflict
            assert row["unresolved"] == 9 * missing
            assert row["recovered"] == 9 * (not missing and not conflict)
            expected = {"decision": 9 if case == "probes" else 18, "open": 39, "narrow": 30 if missing else 39}
            assert row["rows"] == expected[arm]
    stats = report["summary"]["strategies"]
    assert stats["decision"]["complete"] == stats["open"]["complete"] == 4
    assert stats["narrow"]["complete"] == 2
    assert stats["decision"]["recovered"] == stats["open"]["recovered"] == 36
    assert stats["narrow"]["recovered"] == 18
    assert stats["decision"]["extra_bytes"] < stats["open"]["extra_bytes"]


@pytest.mark.parametrize("damage", ["client", "param", "history"])
def test_unbound_data_and_changed_dispatch_inputs_abort_the_run(logs, damage):
    boundary, runner = _boundary(damage)
    with pytest.raises(ValueError):
        task.experiment(boundary, logs)
    assert runner.backend.fetch_pod_logs is None


@pytest.mark.parametrize("damage", ["clone", "order", "fallback", "excluded_fallback", "lost", "mutated"])
def test_backend_source_and_both_filter_modes_are_checked(logs, damage):
    def changed(rows, params):
        shown, n, _, _, removed, excluded = _filter(rows, params)
        if params.model_dump()["filter"] != task.pages._ARGS["filter"]:
            if damage == "clone":
                shown = deepcopy(shown)
            elif damage == "order":
                shown.reverse()
            elif damage == "lost":
                shown.pop()
            elif damage == "mutated":
                rows[0].timestamp_ms += 1
            return shown, n, damage == "fallback", damage == "excluded_fallback", removed, excluded
        return shown, n, False, False, removed, excluded

    logs.filter_logs = changed
    with pytest.raises(ValueError):
        task.experiment(_boundary()[0], logs)


@pytest.mark.parametrize("damage", ["time", "line", "source", "code", "status", "conflict"])
def test_exact_decision_citations_are_checked_against_visible_source_rows(monkeypatch, logs, damage):
    link = task.cart_decision.link

    def wrong(*args, **kwargs):
        data = link(*args, **kwargs)
        if damage == "conflict":
            data["unresolved"].extend(data["conflict"])
            data["conflict"].clear()
        elif data["recovered"]:
            row = data["recovered"][0]
            if damage == "time":
                row["later"]["visible_from"] -= 1
            elif damage == "line":
                row["later"]["error_line"] += 2
            elif damage == "source":
                row["line"] += 1
            elif damage == "code":
                row["later"]["rpc"] = "cartservice.GetCart"
            else:
                row["later"]["code"] = "Internal"
        return data

    monkeypatch.setattr(task.cart_decision, "link", wrong)
    with pytest.raises(ValueError):
        task.experiment(_boundary()[0], logs)


@pytest.mark.parametrize("damage", ["scope", "limit", "completion", "no_query", "mutation"])
def test_only_the_frozen_current_source_can_be_queried(monkeypatch, logs, damage):
    preview = task.cart_decision.preview

    def wrong(history, **kwargs):
        plan = preview(history, **kwargs)
        if damage == "mutation":
            history[1]["content"] += "changed"
        elif damage == "scope":
            plan.queries[0].params["end_time"] = None
        elif damage == "limit":
            plan.queries[0].params["limit"] = 120
        elif damage == "completion":
            return SimpleNamespace(queries=(SimpleNamespace(issued=1, completion_lines=(1,)),))
        else:
            return None
        return plan

    monkeypatch.setattr(task.cart_decision, "preview", wrong)
    boundary, runner = _boundary()
    with pytest.raises(ValueError):
        task.experiment(boundary, logs)
    assert runner.ids == ["entry"]


def test_cli_never_emits_private_exceptions(monkeypatch, capsys):
    path = Mock()
    path.exists.return_value = path.is_symlink.return_value = False
    monkeypatch.setattr(task, "Path", lambda _: path)
    monkeypatch.setattr(task.coach_dispatch, "_dispatcher", Mock(side_effect=ValueError("private failure")))
    with pytest.raises(SystemExit) as error:
        task.main(["--source", "dispatch", "--logs-source", "logs", "--out", "out"])
    assert error.value.code == 2
    path.open.assert_not_called()
    assert capsys.readouterr().err == "Could not verify synthetic cart decision dispatch.\n"
