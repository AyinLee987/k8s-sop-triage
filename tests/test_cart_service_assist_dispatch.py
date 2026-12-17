"""Run both caller-driven arms against in-memory log and query transports."""

import json
from copy import deepcopy

import pytest
from test_cart_decision_dispatch import _boundary
from test_cart_decision_dispatch import logs as logs  # noqa: PLC0414 - shared fixture
from test_service_window_dispatch import Memory
from test_service_window_dispatch import memory as memory  # noqa: PLC0414 - shared fixture

from scripts import cart_service_assist as study


class Transport(Memory):
    def send(self, api, original, expected, history, backend):
        if history:
            return super().send(api, original, expected, history, backend)
        (request,) = expected["tool_calls"]
        assert expected == original and request["function"]["name"] == "fetch_pod_logs"
        call = api.invoke(study.cart.capture.coach_dispatch._worker(request), history, trace_span=None)
        self.messages.extend([expected, call.to_llm_message()])
        history.append(call.to_client_dict())


@pytest.fixture
def api(memory, monkeypatch):
    reply = study.cart.controls.paged.reply

    def partial(folder, template, args, url, pages):
        data = json.loads(reply(folder, template, args, url, pages))
        if "ports:" not in args["jq_expr"]:
            for row in data["results"]:
                del row["ports"]
        return json.dumps(data)

    monkeypatch.setattr(study.cart.controls.paged, "reply", partial)
    return _boundary()[0]


def test_paired_experiment_counts_actual_queries_and_cost(api, logs):
    pools = []

    def create(reverse):
        pools.append(Transport(reverse))
        return pools[-1]

    report = study.experiment(api, logs, None, None, create)
    summary = report["summary"]
    assert len(pools) == summary["log_calls"] == 56 and summary["sources"] == 8
    assert summary["dispatches"] == 156 and summary["model_calls"] == 0
    assert (summary["selected"], summary["no_pair"], summary["ambiguous"]) == (25, 2, 1)
    for i, arm in enumerate(("members_only", "full")):
        costs = [bill for pool in pools[i::2] for bill in pool.costs]
        row = summary["arms"][arm]
        assert len(costs) == row["reads"] == 50
        assert row["arguments_bytes"] == sum(k for k, _ in costs)
        assert row["reply_bytes"] == sum(k for _, k in costs)
        assert row["correct"] == (10, 20)[i] and row.get("missed", 0) == (10, 0)[i]
        assert row["required_review"] == 5
        assert not row.get("unsupported") and not row.get("wrong")
    assert (
        report["by_mode"]["aligned"]
        == report["by_mode"]["slice_port"]
        == {"members_only_missed": 5, "full_correct": 5}
    )
    assert all(a.messages[:2] == b.messages[:2] for a, b in zip(pools[::2], pools[1::2]))
    assert api.invoke.__self__.backend.fetch_pod_logs is None
    for text in (
        "svc:",
        "shippingservice",
        "jq_expr",
        "http.req",
        "synthetic-",
        "192.0.2.",
        "pod_name",
        "tool_call_id",
    ):
        assert text not in json.dumps(report)


@pytest.mark.parametrize("case", study.cart._CASES)
@pytest.mark.parametrize("reverse", (False, True))
def test_first_turn_is_shared_and_full_arm_reads_exactly_the_selected_service(api, logs, case, reverse):
    batch = study.cart.logs_trial.retained._parse(logs, study.cart._wire(case), study.cart.pages._POD)
    outcomes = []
    for full in (False, True):
        session = study.window._Session(api, None, None, Transport(reverse), None)
        prefix, route, outcome = study._arm(session, logs, batch, "slice_port", full=full)
        outcomes.append(deepcopy((prefix, route)))
        if case not in study._EXPECTED:
            assert len(session.history) == 1 and outcome is None and not session.name
            continue
        assert outcome == ("slice_port_difference" if full else "review")
        assert session.name == route.service == study._EXPECTED[case]
        params = [q["result"]["params"] for q in session.history[1:]]
        assert len(params) == 2
        service, slice_args = params[::-1] if reverse else params
        assert service["field_selector"] == "metadata.name=" + route.service
        assert slice_args["label_selector"] == "kubernetes.io/service-name=" + route.service
        assert ("ports:" in slice_args["jq_expr"]) is full
    assert outcomes[0] == outcomes[1]


@pytest.mark.parametrize("problem", ("source", "receipt", "display", "mixed", "arguments", "alias"))
def test_inconsistent_log_packet_never_reaches_a_service_worker(api, logs, problem):
    class Damaged(Transport):
        def send(self, api, original, expected, history, backend):
            assert not history
            super().send(api, original, expected, history, backend)
            result = history[0]["result"]
            reply = self.messages[1]
            if problem == "source":
                result["params"]["namespace"] = "other"
            if problem == "receipt":
                result["data"] += " "
            if problem == "display":
                reply["content"] += " "
            if problem == "mixed":
                reply["images"] = ["private"]
            if problem == "arguments":
                self.messages[0]["tool_calls"][0]["function"]["arguments"] = "{}"
            if problem == "alias":
                result["tool_call_id"] = "other"

    with pytest.raises(ValueError):
        study.experiment(api, logs, None, None, Damaged)
    assert api.invoke.__self__.backend.fetch_pod_logs is None


def test_cli_fails_without_overwriting_or_exposing_exceptions(tmp_path, monkeypatch, capsys):
    failed = []

    def failure(*_):
        failed.append(True)
        raise RuntimeError("private")

    monkeypatch.setattr(study, "reproduce", failure)
    out = tmp_path / "trial.json"
    args = ["--source", "a", "--logs-source", "b", "--jq", "c", "--out", str(out)]
    with pytest.raises(SystemExit):
        study.main(args)
    assert not out.exists() and "private" not in capsys.readouterr().err
    out.write_bytes(b"unchanged")
    with pytest.raises(SystemExit):
        study.main(args)
    assert failed == [True] and out.read_bytes() == b"unchanged"
