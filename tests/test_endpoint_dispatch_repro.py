"""No jq, locked source, model or cluster required. All replies are synthetic."""

import json
from types import SimpleNamespace

import pytest
from test_endpoint_feedback import Call as ToolCallResult
from test_endpoint_feedback import Result

from scripts import endpoint_dispatch_repro as trial


def _api():
    """Fresh dispatcher class per test. The actual optional adapter wraps its method."""

    def structured(status, params, data, return_code):
        assert return_code == 0
        return Result(status, params, json.dumps(data))

    def guard(name, params, history):
        if any(c["tool_name"] == name and c["result"]["params"] == params for c in history):
            error = Result("error", params, "")
            error.error = "Refusing to run this tool call (test)"
            return error
        return None

    class Dispatcher:
        tool_executor = SimpleNamespace()

        def _invoke_llm_tool_call(self, request, history, **kwargs):
            name = request.function.name
            params = json.loads(request.function.arguments)
            response = guard(name, params, history)
            if response is None:
                context = SimpleNamespace(tool_call_id=request.id, tool_name=name)
                response = self.tool_executor.get_tool_by_name(name).invoke(params, context)
            return ToolCallResult(request.id, name, response)

    return SimpleNamespace(
        invoke=Dispatcher()._invoke_llm_tool_call,
        guard=guard,
        structured_type=structured,
        result_type=ToolCallResult,
    )


def _out(rows):
    text = "".join(json.dumps(r) + "\n" for r in rows)
    return SimpleNamespace(returncode=0, stderr=b"", stdout=text.encode("ascii"))


def _jq(program, payload):
    if program in (trial._INITIAL, trial._REPEATED):
        return SimpleNamespace(
            returncode=5, stdout=b"", stderr=b'jq: error (at <stdin>:1): Cannot index string with string "ip"\n'
        )
    assert program == trial._CORRECT
    return _out(
        [
            {"owner": s["metadata"]["name"], "peers": [ip for ep in s["endpoints"] for ip in ep["addresses"]]}
            for s in json.loads(payload)["items"]
            if s["metadata"]["labels"]["cohort"] == "chosen"
        ]
    )


def test_only_the_changed_second_decision_recovers_the_per_slice_addresses():
    invocations = []

    def run(code, data):
        invocations.append(code)
        return _jq(code, data)

    result = trial.experiment(_api(), run)
    assert invocations == [trial._INITIAL, trial._REPEATED, trial._INITIAL, trial._CORRECT]
    assert result["synthetic"] and result["model_calls"] == 0
    assert result["hint_ignored"] == {
        "requests": 2,
        "backend_calls": 2,
        "outer_successes": 2,
        "hints": 2,
        "jq_errors": 2,
        "second_slices": 0,
        "second_addresses": 0,
    }
    assert result["offer_adopted"] == {
        "requests": 2,
        "backend_calls": 2,
        "outer_successes": 2,
        "hints": 1,
        "jq_errors": 1,
        "second_slices": 2,
        "second_addresses": 4,
    }
    assert result["controls"] == {
        "exact_repeat_blocked": True,
        "corrected_repeat_blocked": True,
        "peer_collision_held": True,
        "different_filter_held": True,
        "worker_only_rejected": True,
        "omitted_null_guard_miss": True,
        "omitted_null_held": True,
    }
    assert result == trial.experiment(_api(), _jq)
    for private in ("192.0.2.", "2001:db8", ".items", ".ip", "synthetic-", "Cannot index", "jq_expr"):
        assert private not in json.dumps(result)


@pytest.mark.parametrize("field", ["namespace", "jq_expr", "kind", "field_selector", "extra"])
def test_never_dispatch_nonfixture_arguments(field):
    params = {**trial._params(trial._CORRECT), field: "arbitrary input"}
    with pytest.raises(ValueError):
        trial._backend(lambda *_: pytest.fail("must not invoke jq"), params)


def test_never_execute_an_unexpected_plan(monkeypatch):
    seen = []

    def run(program, data):
        seen.append(program)
        return _jq(program, data)

    proposal = SimpleNamespace(status="offer", call=2, expression="arbitrary input")
    monkeypatch.setattr(trial.endpoint_dispatch, "plan", lambda *a, **k: (proposal,))
    with pytest.raises(ValueError):
        trial.experiment(_api(), run)
    assert seen == [trial._INITIAL]


@pytest.mark.parametrize("defect", ["swap", "alias", "missing", "extra", "order"])
def test_matching_global_counts_cannot_prove_per_slice_correctness(defect):
    def wrong(program, payload):
        rows = [json.loads(s) for s in _jq(program, payload).stdout.splitlines()]
        if defect == "swap":
            rows[0]["peers"], rows[1]["peers"] = rows[1]["peers"], rows[0]["peers"]
        elif defect == "alias":
            rows[0]["hosts"] = rows[0].pop("peers")
        elif defect == "missing":
            rows.pop()
        elif defect == "extra":
            rows.append(rows[0])
        else:
            rows[0]["peers"].reverse()
        return _out(rows)

    with pytest.raises(ValueError):
        trial._backend(wrong, trial._params(trial._CORRECT))


def test_bad_jq_diagnostic_does_not_count_as_the_known_error():
    unexpected = SimpleNamespace(returncode=5, stdout=b"", stderr=b"unrelated")
    with pytest.raises(ValueError):
        trial._backend(lambda *_: unexpected, trial._params(trial._INITIAL))


def test_cli_never_publishes_an_unverified_result_or_replaces_a_file(tmp_path, monkeypatch, capsys):
    path = tmp_path / "synthetic.json"
    args = ["--source", "private-path", "--jq", "private-program", "--out", str(path)]

    def fail(*args):
        raise ValueError("private error")

    monkeypatch.setattr(trial, "reproduce", fail)
    with pytest.raises(SystemExit) as ex:
        trial.main(args)
    assert ex.value.code == 2 and not path.exists()
    output = capsys.readouterr()
    assert not output.out and "private" not in output.err
    monkeypatch.setattr(trial, "reproduce", lambda *a: {"synthetic": True})
    assert trial.main(args) == 0
    monkeypatch.setattr(trial, "reproduce", lambda *a: pytest.fail("existing artifact"))
    with pytest.raises(SystemExit):
        trial.main(args)
    assert json.loads(path.read_bytes()) == {"synthetic": True}
