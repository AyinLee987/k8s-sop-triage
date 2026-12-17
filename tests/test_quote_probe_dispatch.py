"""Replay the joint cart fixture with independent synthetic tool responses."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_cart_decision_dispatch as harness
from test_cart_feedback import Call
from test_log_funnel import POD
from test_quote_linked import panel

from scripts import quote_inquiry_trial as trial
from scripts import quote_probe_dispatch as dispatch


class Dispatcher:
    def __init__(self, damage=""):
        self.damage = damage
        self.backend = SimpleNamespace(fetch_pod_logs=None)
        self.lookup = lambda name: SimpleNamespace(_toolset=self.backend)
        self.tool_executor = SimpleNamespace(get_tool_by_name=self.lookup)
        self.reads = []
        self.repeats = 0

    def invoke(self, request, history, trace_span):
        args = json.loads(request.function.arguments)
        name = request.function.name
        repeated = any(c["result"]["params"] == args for c in history)
        if name == dispatch.log_retry.TOOL:
            result = self.backend.fetch_pod_logs(SimpleNamespace(model_dump=lambda: args))
        elif repeated and self.damage != "reenter":
            self.repeats += 1
            reason = dispatch.log_retry.REPEAT_TEXT
            result = {"status": "error", "params": args, "data": "", "error": reason}
            if self.damage == "false_block":
                result["status"] = "success"
            if self.damage == "other_failure":
                result["error"] = "other failure"
        else:
            tool = self.tool_executor.get_tool_by_name(name, user_id=None)
            if self.damage == "param":
                args["page"] = "other"
            context = SimpleNamespace(tool_name=name, tool_call_id=request.id)
            if self.damage == "context":
                context.tool_call_id = "other"
            result = tool._invoke(args, context)
            self.reads.append(args.copy())
            if self.damage == "history":
                history.append(result)
            if self.damage == "body":
                result["data"] += " "
            if self.damage == "dual":
                result["error"] = "unverified"
            if self.damage == "params":
                result["params"] = {**args, "page": "other"}
            if self.damage == "twice":
                tool._invoke(args, context)
        call = Call({"tool_call_id": request.id, "tool_name": name, "result": result})
        if repeated:
            call.body = dispatch.log_retry.REPEAT_TEXT + ":\n\n"
        if history and self.damage == "id":
            call.data["tool_call_id"] = "other"
        if history and self.damage == "response":
            call.body += " "
        return call


def boundary(damage=""):
    runner = Dispatcher(damage)
    api = SimpleNamespace(
        invoke=runner.invoke,
        structured_type=dict,
        tool_type=SimpleNamespace,
        counts=SimpleNamespace(errors=0, backend_calls=0),
    )
    return api, runner


@pytest.fixture
def logs(monkeypatch):
    monkeypatch.setattr(dispatch.cart_filter, "_POD", POD)
    monkeypatch.setitem(dispatch.cart_filter._ARGS, "pod_name", POD)
    monkeypatch.setattr(dispatch.retained, "_parse", harness._parse)
    return SimpleNamespace(
        FetchPodLogsParams=lambda **args: SimpleNamespace(model_dump=lambda: args),
        filter_logs=harness._filter,
        format_logs=lambda logs, **kw: "\n".join(r.content for r in logs),
        add_metadata=harness._metadata,
    )


def test_every_fixed_order_and_both_alternatives_start_with_the_same_failure(logs):
    api, runner = boundary()
    sample, _ = panel()
    before = deepcopy(sample)
    report = trial.measure(api, logs, sample)
    assert sample == before
    assert report == trial.measure(boundary()[0], logs, sample[::-1])
    assert report["dispatches"] == {"frontend": 56, "probes": 92, "blocked": 6}
    assert len(runner.reads) == 92 and runner.repeats == 6
    assert all(args["request"] == "example-4" for args in runner.reads)
    assert runner.backend.fetch_pod_logs is None
    assert runner.tool_executor.get_tool_by_name is runner.lookup
    plans = report["strategies"]
    assert len(plans) == 8
    fixed = [plan for name, plan in plans.items() if "-" in name]
    assert [max(row[n]["located"] for row in fixed) for n in range(4)] == [0, 2, 5, 6]
    assert [min(row[n]["reads"] for row in fixed) for n in range(4)] == [0, 6, 10, 11]
    assert [(row["reads"], row["located"], row["fields"]) for row in plans["adaptive"]] == [
        (0, 0, 0),
        (6, 2, 12),
        (10, 6, 22),
        (10, 6, 22),
    ]
    for row in plans["combined"][1:]:
        assert (row["reads"], row["located"], row["fields"]) == (6, 6, 36)
        assert 0 < row["bytes"] < plans["adaptive"][2]["bytes"]
    for plan in plans.values():
        for row in plan:
            assert row["false"] == row["success_reads"] == 0
            assert row["pending"] + row["located"] == 6
    for private in ("example-", "http.req.id", "unknown service", "Unimplemented", "paymentservice", POD):
        assert private not in json.dumps(report)


@pytest.mark.parametrize(
    "issue",
    [
        "reenter",
        "false_block",
        "other_failure",
        "param",
        "context",
        "history",
        "body",
        "dual",
        "params",
        "twice",
        "id",
        "response",
    ],
)
def test_scope_and_duplicate_checks_restore_tools_on_failure(logs, issue):
    api, runner = boundary(issue)
    row = panel()[0][0]
    session = dispatch.Session(api, logs, row["lines"])
    with pytest.raises(ValueError):
        trial._trace(session, trial._reader(row), None, True)
    assert runner.backend.fetch_pod_logs is None
    assert runner.tool_executor.get_tool_by_name is runner.lookup


@pytest.mark.parametrize(
    "page,keys",
    [
        ("entry", {"registered", "intercepted", "handled"}),
        ("returns", {"method_return", "dispatch_return"}),
        ("client", {"inner_client"}),
        ("all", {"registered", "intercepted", "handled", "method_return", "dispatch_return", "inner_client"}),
    ],
)
def test_reader_only_accepts_actual_target_and_returns_only_authorized_fields(page, keys):
    sample, _ = panel()
    row = sample[0]
    row["lines"] = [line.replace("example-4", "changed-id") for line in row["lines"]]
    row["observation"]["case"] = None
    read = trial._reader(row)
    result = read("changed-id", page)
    assert set(result) == keys | {"request", "page", "bound", "single", "tap", "caller"}
    for wrong in ("example-4", "example-2", "example-5", "missing"):
        with pytest.raises(ValueError):
            read(wrong, page)
    with pytest.raises(ValueError):
        trial._reader(sample[-1])("example-4", page)
    with pytest.raises(ValueError):
        read("changed-id", "case")


def test_swapping_grader_labels_does_not_steer_the_lookup(logs):
    api, runner = boundary()
    sample, _ = panel()
    sample[0]["observation"]["case"], sample[1]["observation"]["case"] = "recommendation", "payment"
    with pytest.raises(ValueError):
        trial.measure(api, logs, sample)
    assert runner.reads[:2] == [{"request": "example-4", "page": "entry"}] * 2
