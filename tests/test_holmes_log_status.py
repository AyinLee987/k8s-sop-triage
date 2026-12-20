"""The source adapter must not install either method on a mismatched host."""

import sys
from types import ModuleType

import pytest

from scripts import holmes_log_status as cli


@pytest.fixture
def host(tmp_path, monkeypatch):
    sources = {
        cli._MAIN: b"def ask(): pass\ndef run(): pass",
        cli._LIMIT: b"def compact_if_necessary(): pass",
        cli._STREAM: b"""
class ToolCallingLLM:
    def call_stream(self): pass
    def _invoke_llm_tool_call(self): pass
    def _call_stream(self, arg=5, *, flag=False): return (arg,flag)
""",
        cli._LOGS: b"""
def filter_logs(): pass
class KubernetesLogsToolset:
    def _fetch_kubectl_logs(self): pass
    def _parse_kubectl_logs(self): pass
    def fetch_pod_logs(self, params): return params
""",
    }
    modules = []
    for file, raw in sources.items():
        obj = ModuleType(file)
        obj.__file__ = str(tmp_path.resolve() / "holmes" / file)
        exec(compile(raw, obj.__file__, "exec", dont_inherit=True), vars(obj))  # noqa: S102 - static local fixture
        modules.append(obj)
    entry, limiter, stream, logs = modules
    stream.compact_if_necessary = limiter.compact_if_necessary
    monkeypatch.setattr(cli, "verified", lambda root: sources)
    monkeypatch.setattr(
        cli.cart_stream_source,
        "with_windows",
        lambda text, **kw: (
            text.replace("return (arg,flag)", "return ('adapted',arg,flag)")
            if kw == {"fractional_only": True, "source_status": True}
            else text
        ),
    )
    return tmp_path, entry, stream, logs, limiter


def test_no_partial_or_double_install_and_unwind_even_on_exit(host):
    _, _, stream, logs, _ = host
    tool = logs.KubernetesLogsToolset
    cls = stream.ToolCallingLLM
    original, fetch = cls._call_stream, tool.fetch_pod_logs
    params = object()
    with pytest.raises(SystemExit), cli._bind(*host):
        assert cls()._call_stream() == ("adapted", 5, False)
        assert tool().fetch_pod_logs(params) is params
        with pytest.raises(ValueError), cli._bind(*host):
            pytest.fail("double install")
        assert cls()._call_stream(7, flag=True) == ("adapted", 7, True)
        raise SystemExit(1)
    assert cls._call_stream is original and tool.fetch_pod_logs is fetch
    assert cls()._call_stream() == (5, False)


@pytest.mark.parametrize("change", ["ask", "path", "limiter", "dispatch", "parse", "filter"])
def test_refuse_drift_before_wrapping(host, change):
    _, entry, stream, logs, limiter = host
    cls, tool = stream.ToolCallingLLM, logs.KubernetesLogsToolset
    original, fetch = cls._call_stream, tool.fetch_pod_logs
    target, field = {
        "ask": (entry, "ask"),
        "path": (entry, "__file__"),
        "limiter": (limiter, "compact_if_necessary"),
        "dispatch": (cls, "_invoke_llm_tool_call"),
        "parse": (tool, "_parse_kubectl_logs"),
        "filter": (logs, "filter_logs"),
    }[change]
    setattr(target, field, "wrong.py" if change == "path" else lambda: None)
    with pytest.raises(ValueError), cli._bind(*host):
        pytest.fail("installed")
    assert cls._call_stream is original and tool.fetch_pod_logs is fetch


def test_no_default_mode(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["launcher", "investigate"])
    with pytest.raises(SystemExit, match="pilot ask"):
        cli.main()
