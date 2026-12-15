"""No upstream installation. The standalone replay additionally checks real Pydantic objects."""

import copy
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType, SimpleNamespace

import pytest
from test_log_arguments import ERR, FIXED, SECRET, broken, trace

from scripts import holmes_log_feedback as launcher
from scripts import log_feedback_repro as repro
from triage import log_arguments, log_feedback
from triage.trajectory import review


class Result:
    def __init__(self, status, params, error):
        self.status = SimpleNamespace(value=status)
        self.params = params
        self.error = error


class Call:
    model_fields = model_fields_set = ("tool_call_id", "tool_name", "result", "description")

    def __init__(self, tool_call_id, tool_name, result, description=""):
        self.tool_call_id = tool_call_id
        self.tool_name = tool_name
        self.result = result
        self.description = description

    @classmethod
    def model_construct(cls, _fields_set, **kwargs):
        assert _fields_set == cls.model_fields_set
        return cls(**kwargs)

    @classmethod
    def model_validate(cls, raw):
        return cls(raw["tool_call_id"], raw["tool_name"], Result(**raw["result"]))

    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        meta = dict(extra_metadata or {}, tool_name=self.tool_name, tool_call_id=self.tool_call_id)
        text = "tool_call_metadata=" + json.dumps(meta, separators=(",", ":")) + self.result.error + ":\n\n"
        return {"role": "tool", "tool_call_id": self.tool_call_id, "name": self.tool_name, "content": text}

    def to_client_dict(self):
        return {"id": self.tool_call_id, "error": self.result.error, "params": self.result.params}


def pair(raw=None):
    req = repro._request("opaque", "fetch_pod_logs", broken() if raw is None else raw)
    call = Call(req.id, req.function.name, Result("error", {}, ERR))
    return req, call


@pytest.mark.parametrize("missing", [False, True])
def test_only_the_model_message_changes_and_no_second_tool_call(missing):
    req, call = pair(broken(replacement="" if missing else None))
    original = call.to_llm_message()
    params = copy.deepcopy(req)
    previous = [{}]
    used = []

    def invoke(self, tool_to_call, previous_tool_calls, **kwargs):
        used.append((self, tool_to_call, previous_tool_calls, kwargs))
        return call

    changed = log_feedback.adapt(invoke, Call)
    tagged = changed(1, tool_to_call=req, previous_tool_calls=previous, tool_number=3)
    assert used == [(1, req, previous, {"tool_number": 3})]
    assert params == req and previous == [{}]
    assert call.to_client_dict() == tagged.to_client_dict()
    assert call.to_llm_message() == original
    added = tagged.to_llm_message()["content"].removeprefix(original["content"])
    assert "请求已写 namespace" in added and "filter" in added
    assert ("缺少值" if missing else "双引号") in added
    assert tagged.to_llm_message()["content"] == original["content"] + added
    assert all(s not in added for s in (SECRET, FIXED["pod_name"], FIXED["start_time"], req.id))
    metadata = {"arbitrary": "secret"}
    assert tagged.to_llm_message(metadata) == call.to_llm_message(metadata)


@pytest.mark.parametrize(
    "change",
    [
        "wrong_tool",
        "wrong_id",
        "wrong_response",
        "unrelated_error",
        "status",
        "params",
        "no_function",
        "malformed_elsewhere",
        "actual_empty",
        "missing_namespace",
        "success",
        "blocked",
    ],
)
def test_unrelated_results_not_even_cloned(change):
    req, call = pair()
    if change == "wrong_tool":
        req.function.name = "other"
    elif change == "wrong_response":
        call.tool_name = "other"
    elif change == "wrong_id":
        req.id += "x"
    elif change == "unrelated_error":
        call.result.error += " unrelated"
    elif change == "status":
        call.result.status.value = "no_data"
    elif change == "params":
        call.result.params = None
    elif change == "no_function":
        del req.function
    elif change == "malformed_elsewhere":
        req.function.arguments = broken() + "oops"
    elif change == "actual_empty":
        req.function.arguments = "{}"
    elif change == "missing_namespace":
        req.function.arguments = '{"pod_name":"synthetic"}'
    elif change == "success":
        call.result.status.value = "success"
    else:
        call.result.error = "Refusing to run this tool call"
    assert log_feedback.adapt(lambda *_: call, Call)(None, req, []) is call


@pytest.mark.parametrize(
    "change",
    [
        {"content": "partial :\n\n"},
        {"content": [{"type": "text", "text": ERR}]},
        {"role": "assistant"},
        {"name": "foreign"},
        {"tool_call_id": "foreign"},
    ],
)
def test_never_alter_unrecognized_message_shapes(change):
    _, call = pair()
    msg = {**call.to_llm_message(), **change}
    assert log_feedback._message(msg, call, "example") is msg


def test_same_id_concurrent_independent_requests_no_global_hint_table():
    changed = log_feedback.adapt(lambda call, *_: call, Call)

    def run(i):
        req, call = pair(broken(key="start_time") if i % 2 else broken(replacement=""))
        return changed(call, req)

    with ThreadPoolExecutor(max_workers=8) as pool:
        out = list(pool.map(run, range(80)))
    for i, item in reversed(list(enumerate(out))):
        msg = item.to_llm_message()["content"]
        assert msg.count("[日志参数复核]") == 1
        assert ("start_time 的字符串值" if i % 2 else "filter 缺少值") in msg


def test_install_checks_type_and_single_binding(monkeypatch):
    class Dispatcher:
        def _invoke_llm_tool_call(self, *_args):
            return pair()[1]

    with pytest.raises(ValueError):
        log_feedback.install(Dispatcher, Call)
    monkeypatch.setitem(globals(), "ToolCallResult", Call)
    log_feedback.install(Dispatcher, Call)
    result = Dispatcher()._invoke_llm_tool_call(pair()[0], [])
    assert "[日志参数复核]" in result.to_llm_message()["content"]
    with pytest.raises(ValueError):
        log_feedback.install(Dispatcher, Call)
    log_feedback.check_loaded(Call, Result)


@pytest.mark.parametrize("change", ["marker", "suffix", "whitespace", "duplicate", "query", "metadata"])
def test_a_future_saved_trace_must_have_the_matching_hint_and_mode(change):
    record = trace(later=[])
    original = review(record)
    record["log_feedback_mode"] = log_feedback.MODE
    msg = record["messages"][1]
    addition = log_arguments.hint(log_arguments.diagnose(broken()))
    msg["content"] += addition
    tr = review(record)
    assert tr == original
    note = log_arguments.inspect(record, tr)
    assert note["rows"][0]["feedback"] == log_feedback.MODE
    assert "已写入消息" in log_arguments.markdown(note)
    if change == "marker":
        del record["log_feedback_mode"]
    elif change == "suffix":
        msg["content"] += "x"
    elif change == "whitespace":
        msg["content"] = msg["content"].replace("\n\n", "\n")
    elif change == "duplicate":
        msg["content"] += addition
    elif change == "query":
        record["messages"][0]["tool_calls"][0]["function"]["arguments"] = broken(key="start_time")
    else:
        msg["content"] = msg["content"].replace('"0"', '"foreign"')
    assert not log_arguments.inspect(record, review(record))


def test_replay_requires_original_text_and_preserves_the_input():
    record = trace(later=[])
    record["num_compactions"] = 0
    record["messages"][1]["name"] = "fetch_pod_logs"
    original = copy.deepcopy(record)
    audit = repro.audit(record, Call)
    assert record == original and audit["messages"] == 1
    [note] = audit["hints"]
    assert note["visible_from"] == 2 and note["later_turns"] == 1
    assert SECRET not in json.dumps(audit)
    for extra in ({"num_compactions": 1}, {"log_feedback_mode": "foreign"}):
        with pytest.raises(ValueError):
            repro.audit({**record, **extra}, Call)
    record["messages"][1]["content"] += "unverified"
    with pytest.raises(ValueError):
        repro.audit(record, Call)


def test_cli_errors_keep_payloads_private(tmp_path, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(repro, "reproduce", fail)
    with pytest.raises(SystemExit) as e:
        repro.main(["--source", str(tmp_path)])
    captured = capsys.readouterr()
    assert e.value.code == 2 and not captured.out and SECRET not in captured.err


@pytest.mark.parametrize("enable_ms", [False, True])
def test_launcher_handles_own_flags_and_installs_before_ask(monkeypatch, tmp_path, enable_ms):
    args = ["ask", "user prompt", "--foo"]
    history = []
    monkeypatch.setattr(sys, "argv", ["entry", *(["--with-window-ms"] if enable_ms else []), *args])
    monkeypatch.setattr(log_feedback, "installed_root", lambda: tmp_path)
    holmes = ModuleType("holmes")
    cli = ModuleType("holmes.main")
    cli.run = lambda: history.append(("start", list(sys.argv)))
    monkeypatch.setitem(sys.modules, "holmes", holmes)
    monkeypatch.setitem(sys.modules, "holmes.main", cli)
    monkeypatch.setattr(launcher, "_configure", lambda r, ms: history.append((r, ms)))
    launcher.main()
    assert history == [(tmp_path, enable_ms), ("start", ["holmes", *args])]


@pytest.mark.parametrize("issue", [None, "wrong_location", "changed_binding", "reinstall"])
@pytest.mark.parametrize("with_window", [False, True])
def test_adapter_initialization_checks_selected_dispatcher_and_combination(
    tmp_path, monkeypatch, issue, with_window
):
    history = []
    logs = SimpleNamespace()
    core = ModuleType("holmes.core")
    monkeypatch.setitem(sys.modules, "holmes.core", core)
    monkeypatch.setitem(sys.modules, "holmes", ModuleType("holmes"))
    for name in ("json_schema_coerce", "models", "safeguards", "tools", "tool_calling_llm"):
        mod = ModuleType("holmes.core." + name)
        mod.__file__ = str(tmp_path / "holmes/core" / (name + ".py"))
        setattr(core, name, mod)
    core.models.ToolCallResult = Call
    core.tools.StructuredToolResult = Result

    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call, previous_tool_calls):
            history.append("dispatched")
            return pair()[1]

    monkeypatch.setitem(globals(), "ToolCallResult", Call if issue != "changed_binding" else object)
    core.tool_calling_llm.ToolCallingLLM = Dispatcher
    if issue == "wrong_location":
        core.safeguards.__file__ = str(tmp_path / "unexpected.py")
    if issue == "reinstall":
        log_feedback.install(Dispatcher, Call)
    monkeypatch.setattr(launcher, "load_logs", lambda *_: logs)
    monkeypatch.setattr(launcher.log_precision, "install", lambda d: history.append("window"))
    monkeypatch.setattr(launcher.log_precision, "check_loaded", lambda m: history.append("checked"))
    if issue:
        with pytest.raises((SystemExit, ValueError)):
            launcher._configure(tmp_path, with_window)
        assert "dispatched" not in history
    else:
        launcher._configure(tmp_path, with_window)
        assert history == (["window", "checked"] if with_window else [])
        call = Dispatcher()._invoke_llm_tool_call(tool_to_call=pair()[0], previous_tool_calls=[])
        assert "双引号" in call.to_llm_message()["content"]
        assert history.count("dispatched") == 1
