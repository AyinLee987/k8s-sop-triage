"""Offline harness tests. The command-line experiment additionally exercises pinned upstream code."""

import hashlib
import json
import re
from threading import Lock
from types import SimpleNamespace

import pytest

from scripts import log_arguments_repro as repro
from triage import log_feedback

PRIVATE = "opaqueprivatevalue"


def test_source_pins_cover_dispatch_and_input_path():
    assert repro.SHA == "27c623ee3ab074734cf0d72964bafd11245b5f80"
    assert set(log_feedback.HASHES) == {
        "core/json_schema_coerce.py",
        "core/models.py",
        "core/safeguards.py",
        "core/tools.py",
        "core/tool_calling_llm.py",
        "plugins/toolsets/logging_utils/logging_api.py",
        "plugins/toolsets/utils.py",
    }
    assert all(re.fullmatch(r"[a-f0-9]{64}", value) for value in log_feedback.HASHES.values())


def test_all_hashes_checked_before_any_execution_or_optional_import(tmp_path, monkeypatch, capsys):
    with pytest.raises(ValueError, match="missing"):
        repro.load(tmp_path)
    payload = b"raise AssertionError('source executed')\n"
    pins = {}
    for name in log_feedback.HASHES:
        path = tmp_path / "holmes" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        pins[name] = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(log_feedback, "HASHES", pins)
    assert set(log_feedback.verified(tmp_path)) == set(pins)
    path.write_bytes(PRIVATE.encode())
    with pytest.raises(ValueError, match="digest"):
        repro.load(tmp_path)
    with pytest.raises(SystemExit) as info:
        repro.main(["--source", str(tmp_path)])
    captured = capsys.readouterr()
    assert info.value.code == 2 and not captured.out
    assert "incomplete" in captured.err and PRIVATE not in captured.err


def test_synthetic_pairs_change_only_one_quote_pair():
    cases = list(repro._cases())
    assert [key for defect, key, _ in cases if defect == "unquoted"] == [
        "filter",
        "exclude_filter",
        "start_time",
        "end_time",
    ]
    complete = []
    for defect, key, raw in cases:
        problem = repro.diagnose(raw)
        if defect == "empty_object":
            assert not problem and json.loads(raw) == {}
        elif defect == "missing_value":
            assert problem.key == key and problem.quoted is None
        else:
            assert problem.key == key and len(problem.params) == 7
            full = problem.quoted
            value = problem.params[key]
            assert full.replace(json.dumps(value), value) == raw
            complete.append(full)
    assert len(set(complete)) == 1
    assert repro.replay(None, complete[0]) is None


@pytest.mark.parametrize("raw", ["[]", "null", None, '{"pod_name":"x"}', '{"filter":', " " * 4097])
def test_unknown_inputs_do_not_reach_the_dispatcher(raw):
    assert repro.replay(None, raw) is None


def fake_api(calls):
    """Inspect the harness's branch histories. The CLI verifies actual Holmes behavior."""
    counts = SimpleNamespace()

    def invoke(request, history, **kwargs):
        stage = request.id
        calls.append((stage, len(history)))
        if stage != "before":
            assert history == [{"tool_name": "fetch_pod_logs", "result": {"params": {}}}]
        raw = request.function.arguments
        try:
            params = json.loads(raw)
        except json.JSONDecodeError:
            params = {}
            counts.warnings += 1
        if stage == "after":
            assert PRIVATE in params["filter"]
            counts.backend_calls += 1
            error = None
        elif stage == "repeated":
            error = "Refusing to run this tool call"
        else:
            error = 'Tool call failed: Missing param "namespace"'
        return SimpleNamespace(
            result=SimpleNamespace(error=error, params=params, status=SimpleNamespace(value="success")),
            to_llm_message=lambda: {"tool_call_id": stage, "content": error or "accepted"},
            to_client_dict=lambda: {"tool_name": request.function.name, "result": {"params": params}},
        )

    return SimpleNamespace(lock=Lock(), counts=counts, invoke=invoke)


def test_no_raw_text_or_implicit_fill_and_identical_branch_history(capsys, caplog):
    calls = []
    api = fake_api(calls)
    for defect, _, raw in repro._cases():
        calls.clear()
        note = repro.replay(api, raw.replace("added", PRIVATE))
        assert note["defect"] == defect and PRIVATE not in json.dumps(note)
        assert note["before"]["status"] == "missing_namespace"
        assert note["before"]["warnings"] == int(defect != "empty_object")
        assert note["repeated"]["status"] == "repeat_blocked"
        assert calls[:2] == [("before", 0), ("repeated", 1)]
        if defect == "unquoted":
            assert calls[2:] == [("after", 1)]
            assert note["after"] == {
                "status": "reached_backend",
                "params": 7,
                "backend_calls": 1,
                "warnings": 0,
            }
        else:
            assert len(calls) == 2 and note["after"] is None
    captured = capsys.readouterr()
    assert not captured.out and not captured.err and PRIVATE not in caplog.text


def test_unexpected_upstream_exception_cannot_echo_the_request(capsys, caplog):
    def crash(request, *_args, **_kwargs):
        raise RuntimeError(request.function.arguments)

    api = fake_api([])
    api.invoke = crash
    raw = next(repro._cases())[2].replace("added", PRIVATE)
    with pytest.raises(ValueError, match="argument comparison failed") as info:
        repro.replay(api, raw)
    captured = capsys.readouterr()
    assert PRIVATE not in str(info.value) + captured.out + captured.err + caplog.text


def test_learning_replay_is_scoped_to_confirmed_failures_without_exporting_queries(tmp_path):
    from test_log_arguments import FIXED, broken, trace

    raw = trace(broken({**FIXED, "filter": PRIVATE}), later=[])
    path = tmp_path / "FL02-r1.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    calls = []
    result = repro.learning(fake_api(calls), path)
    assert result["runs"] == result["log_calls"] == result["invalid_arguments"] == 1
    (item,) = result["replayed"]
    assert item["source"] == "FL02-r1" and item["call"] == 1
    assert item["after"]["backend_calls"] == 1 and not item["same_parameters_later"]
    assert PRIVATE not in json.dumps(result)
    assert calls == [("before", 0), ("repeated", 1), ("after", 1)]
    raw["messages"][1]["content"] += PRIVATE
    path.write_text(json.dumps(raw), encoding="utf8")
    assert repro.learning(fake_api(calls), path)["replayed"] == []
    assert len(calls) == 3
    with pytest.raises(ValueError):
        repro.learning(fake_api([]), tmp_path / "other.json")
    raw["messages"].pop(1)
    path.write_text(json.dumps(raw), encoding="utf8")
    with pytest.raises(ValueError):
        repro.learning(fake_api([]), path)
