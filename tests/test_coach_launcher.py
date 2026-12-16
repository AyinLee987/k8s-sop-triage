"""Check isolated argument handling and startup order with in-memory Holmes substitutes only."""

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from scripts import holmes_log_feedback as launcher
from triage import (
    cart_feedback,
    coach_feedback,
    endpoint_feedback,
    log_feedback,
    log_precision,
)

COACH = "--with-coach-feedback"
CART = "--with-cart-feedback"
ENDPOINT = "--with-endpoint-feedback"
WINDOW = "--with-window-ms"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    events = []

    def module(name):
        item = ModuleType(name)
        item.__file__ = str(tmp_path.joinpath(*name.split(".")).with_suffix(".py"))
        monkeypatch.setitem(sys.modules, name, item)
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], child, item)
        return item

    # Populate the entire import path before invoking the launcher. There is
    # no filesystem package path on these substitutes and no upstream dispatcher.
    module("holmes")
    main = module("holmes.main")
    core = module("holmes.core")
    for child in ("json_schema_coerce", "models", "safeguards", "tool_calling_llm", "tools"):
        module("holmes.core." + child)
    core.models.ToolCallResult = result = object()
    core.tools.StructuredToolResult = structured = object()
    core.tool_calling_llm.ToolCallingLLM = dispatcher = object()

    module("holmes.plugins")
    tools = module("holmes.plugins.toolsets")
    tools.USE_LEGACY_KUBERNETES_LOGS = False
    logs = module("holmes.plugins.toolsets.kubernetes_logs")
    utils = module("holmes.plugins.toolsets.utils")
    module("holmes.plugins.toolsets.logging_utils")
    module("holmes.plugins.toolsets.logging_utils.logging_api")
    logs.process_timestamps_to_int = utils.process_timestamps_to_int = object()
    logs.to_unix_ms = utils.to_unix_ms = object()

    def run():
        events.append(("run", list(sys.argv)))
        return 17

    main.run = run
    loader = launcher.load_logs

    def verify_logs(root):
        events.append(("logs", root))
        assert loader(root) is logs
        return logs

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected secondary feedback adapter")

    monkeypatch.setattr(log_feedback, "installed_root", lambda: tmp_path)
    monkeypatch.setattr(launcher, "load_logs", verify_logs)
    monkeypatch.setattr(log_precision, "install", lambda ns: events.append(("window", ns is vars(logs))))
    monkeypatch.setattr(log_precision, "check_loaded", lambda obj: events.append(("precision", obj)))
    for adapter in (log_feedback, cart_feedback, endpoint_feedback):
        monkeypatch.setattr(adapter, "check_loaded", unexpected)
        monkeypatch.setattr(adapter, "install", unexpected)
    monkeypatch.setattr(coach_feedback, "check_loaded", lambda *args: events.append(("check", *args)))
    monkeypatch.setattr(coach_feedback, "install", lambda *args: events.append(("install", *args)))
    return SimpleNamespace(
        events=events,
        core=core,
        tools=tools,
        logs=logs,
        result=result,
        structured=structured,
        dispatcher=dispatcher,
    )


@pytest.mark.parametrize("window", [False, True])
def test_opt_in_checks_the_log_tool_before_installing_only_coach(cli, monkeypatch, tmp_path, window):
    # Once "ask" starts, even option-looking text belongs to the original CLI.
    tail = ["ask", COACH, "--format", "json"]
    flags = [WINDOW, COACH] if window else [COACH]
    monkeypatch.setattr(sys, "argv", ["launcher", *flags, *tail])
    assert launcher.main() == 17
    expected = [("logs", tmp_path)]
    if window:
        expected.extend([("window", True), ("precision", cli.logs)])
    assert cli.events == [
        *expected,
        ("check", cli.result, cli.structured),
        ("install", cli.dispatcher, cli.result),
        ("run", ["holmes", *tail]),
    ]


@pytest.mark.parametrize(
    "flags",
    [
        (COACH, COACH),
        (CART, COACH),
        (COACH, CART),
        (ENDPOINT, COACH),
        (COACH, ENDPOINT),
        (COACH, WINDOW),
        (WINDOW, COACH, WINDOW),
        (WINDOW, COACH, CART),
    ],
)
def test_mixed_repeated_or_misordered_options_abort_before_configuration(cli, monkeypatch, flags):
    monkeypatch.setattr(sys, "argv", ["launcher", *flags, "ask", "text"])
    monkeypatch.setattr(launcher, "_configure", lambda *_a, **_k: pytest.fail("unexpected adapter dispatch"))
    with pytest.raises(SystemExit):
        launcher.main()
    assert not cli.events


def test_option_after_subcommand_is_plain_input_and_does_not_opt_in(cli, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["launcher", "ask", COACH])

    def capture(root, window, *, adapter=log_feedback):
        assert adapter is log_feedback and not window

    monkeypatch.setattr(launcher, "_configure", capture)
    assert launcher.main() == 17
    assert cli.events == [("run", ["holmes", "ask", COACH])]


@pytest.mark.parametrize("damage", ["legacy", "timestamp", "milliseconds", "log_path", "core_path"])
def test_even_without_window_ms_a_different_log_tool_or_core_cannot_be_used(cli, monkeypatch, tmp_path, damage):
    if damage == "legacy":
        cli.tools.USE_LEGACY_KUBERNETES_LOGS = True
    elif damage == "timestamp":
        cli.logs.process_timestamps_to_int = object()
    elif damage == "milliseconds":
        cli.logs.to_unix_ms = object()
    elif damage == "log_path":
        cli.logs.__file__ = str(tmp_path / "other/kubernetes_logs.py")
    else:
        cli.core.tools.__file__ = str(tmp_path / "other/tools.py")
    monkeypatch.setattr(sys, "argv", ["launcher", COACH, "ask", "text"])
    with pytest.raises(SystemExit):
        launcher.main()
    assert not any(event[0] in {"check", "install", "run"} for event in cli.events)


@pytest.mark.parametrize("step", ["check_loaded", "install"])
def test_an_adapter_failure_never_launches_an_unassisted_session(cli, monkeypatch, step):
    def fail(*args):
        raise SystemExit("synthetic preflight rejection")

    monkeypatch.setattr(coach_feedback, step, fail)
    monkeypatch.setattr(sys, "argv", ["launcher", COACH, "ask", "text"])
    with pytest.raises(SystemExit, match="synthetic preflight rejection"):
        launcher.main()
    assert not any(event[0] in {"install", "run"} for event in cli.events)


def test_laptop_switch_has_one_forwarding_site_and_checks_conflicts_before_setup():
    path = Path(__file__).resolve().parents[1] / "scripts" / "Run-Laptop.ps1"
    text = path.read_text(encoding="utf8")
    header = text[: text.index("$Repo =")]
    assert "[switch]$CoachFeedback" in header
    assert "$useToolCoach = $CoachFeedback -or $CoachFeedbackV2" in header
    clauses = [line for line in header.splitlines() if line.strip().startswith("if ($useToolCoach")]
    assert any("$Prompt -cnotin @('', 'auto', 'v4')" in line for line in clauses)
    for option in ("$AcceptLegacy", "$LogFeedback", "$EndpointFeedback", "$CartFeedback"):
        assert any("$Action -notin @('pilot', 'batch')" in line and option in line for line in clauses)
    assert text.count("'--coach-feedback'") == text.count("'--coach-feedback-v2'") == 1
    assert "if ($CoachFeedback) { $runArgs += '--coach-feedback' }" in text
