"""Exercise the isolated launcher's dispatch without loading a real Holmes entry point."""

import sys
from types import ModuleType

import pytest

from scripts import holmes_log_feedback as launcher
from triage import cart_feedback, endpoint_feedback, log_feedback, log_precision

CART = "--with-cart-feedback"
ENDPOINT = "--with-endpoint-feedback"
WINDOW = "--with-window-ms"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(log_feedback, "installed_root", lambda: tmp_path)
    main = ModuleType("holmes.main")
    main.run = lambda: events.append(list(sys.argv))
    monkeypatch.setitem(sys.modules, "holmes", ModuleType("holmes"))
    monkeypatch.setitem(sys.modules, "holmes.main", main)
    return events


@pytest.mark.parametrize(
    "options", [(CART, CART), (ENDPOINT, CART), (CART, ENDPOINT), (WINDOW, CART, WINDOW), (CART, WINDOW)]
)
def test_invalid_launcher_combination_fails_before_app_import(cli, monkeypatch, options):
    monkeypatch.setattr(sys, "argv", ["launcher", *options, "ask", "text"])
    monkeypatch.setattr(launcher, "_configure", lambda *_a, **_kw: pytest.fail("unexpected installation"))
    with pytest.raises(SystemExit, match="repeated feedback"):
        launcher.main()
    assert not cli


@pytest.mark.parametrize(
    "option,adapter", [(CART, cart_feedback), (ENDPOINT, endpoint_feedback), (None, log_feedback)]
)
@pytest.mark.parametrize("window", [False, True])
def test_only_cart_and_log_require_pod_logs_without_window(cli, tmp_path, monkeypatch, option, adapter, window):
    core = ModuleType("holmes.core")
    monkeypatch.setitem(sys.modules, "holmes.core", core)
    for name in ("json_schema_coerce", "models", "safeguards", "tool_calling_llm", "tools"):
        module = ModuleType(f"holmes.core.{name}")
        module.__file__ = str(tmp_path / "holmes/core" / f"{name}.py")
        setattr(core, name, module)
    core.models.ToolCallResult = result = object()
    core.tools.StructuredToolResult = structured = object()
    core.tool_calling_llm.ToolCallingLLM = llm = object()
    logs = ModuleType("logs")

    def load(root):
        cli.append(("logs", root))
        return logs

    monkeypatch.setattr(launcher, "load_logs", load)
    monkeypatch.setattr(
        log_precision, "install", lambda namespace: cli.append(("window", namespace is vars(logs)))
    )
    monkeypatch.setattr(log_precision, "check_loaded", lambda module: cli.append(("precision", module)))
    monkeypatch.setattr(adapter, "check_loaded", lambda *args: cli.append(("check", *args)))
    monkeypatch.setattr(adapter, "install", lambda *args: cli.append(("install", *args)))
    tail = ["ask", CART, "--format", "json"]
    monkeypatch.setattr(
        sys, "argv", ["launcher", *([WINDOW] if window else []), *([option] if option else []), *tail]
    )
    launcher.main()
    expected = [("logs", tmp_path)] if window or option != ENDPOINT else []
    if window:
        expected.extend([("window", True), ("precision", logs)])
    assert cli == [*expected, ("check", result, structured), ("install", llm, result), ["holmes", *tail]]
