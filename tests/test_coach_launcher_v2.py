"""Startup checks using only the in-memory Holmes modules from the legacy launcher tests."""

import sys

import pytest
import test_coach_launcher as legacy

from scripts import holmes_log_feedback as launcher
from triage import (
    cart_feedback,
    coach_feedback,
    endpoint_feedback,
    log_feedback,
    log_precision,
)

cli = legacy.cli
V2 = "--with-coach-feedback-v2"
MODE = coach_feedback.ARGUMENT_MODE
UNKNOWN = "--with-coach-feedback-v3"


def _observe_v2(cli, monkeypatch, fail=None):
    def check(result, structured, *, mode):
        cli.events.append(("check", result, structured, mode))
        if fail == "check":
            raise SystemExit("synthetic failed preflight")

    def install(dispatcher, result, *, mode):
        cli.events.append(("install", dispatcher, result, mode))
        if fail == "install":
            raise SystemExit("synthetic failed installation")

    monkeypatch.setattr(coach_feedback, "check_loaded", check)
    monkeypatch.setattr(coach_feedback, "install", install)


@pytest.mark.parametrize("window", [False, True])
def test_v2_checks_and_installs_the_same_mode_before_running_with_the_original_ask_tail(
    cli, tmp_path, monkeypatch, window
):
    _observe_v2(cli, monkeypatch)
    flags = [legacy.WINDOW, V2] if window else [V2]
    tail = ["ask", V2, UNKNOWN, legacy.COACH, legacy.WINDOW, "--format", "json"]
    monkeypatch.setattr(sys, "argv", ["launcher", *flags, *tail])
    assert launcher.main() == 17
    expected = [("logs", tmp_path)]
    if window:
        expected.extend([("window", True), ("precision", cli.logs)])
    assert cli.events == [
        *expected,
        ("check", cli.result, cli.structured, MODE),
        ("install", cli.dispatcher, cli.result, MODE),
        ("run", ["holmes", *tail]),
    ]


@pytest.mark.parametrize(
    "prefix,adapter",
    [
        ([], log_feedback),
        ([legacy.COACH], coach_feedback),
        ([legacy.CART], cart_feedback),
        ([legacy.ENDPOINT], endpoint_feedback),
    ],
)
def test_other_adapters_keep_their_two_argument_signatures_and_never_parse_ask_text(
    cli, monkeypatch, prefix, adapter
):
    def check(result, structured, /):
        cli.events.append(("legacy-check", result, structured))

    def install(dispatcher, result, /):
        cli.events.append(("legacy-install", dispatcher, result))

    monkeypatch.setattr(adapter, "check_loaded", check)
    monkeypatch.setattr(adapter, "install", install)
    tail = ["ask", "literal", V2, UNKNOWN]
    monkeypatch.setattr(sys, "argv", ["launcher", *prefix, *tail])
    assert launcher.main() == 17
    assert cli.events[-3:] == [
        ("legacy-check", cli.result, cli.structured),
        ("legacy-install", cli.dispatcher, cli.result),
        ("run", ["holmes", *tail]),
    ]


@pytest.mark.parametrize(
    "prefix",
    [
        (V2, V2),
        (V2, legacy.COACH),
        (legacy.COACH, V2),
        (V2, legacy.CART),
        (legacy.CART, V2),
        (V2, legacy.ENDPOINT),
        (legacy.ENDPOINT, V2),
        (V2, legacy.WINDOW),
        (legacy.WINDOW, legacy.WINDOW, V2),
        (legacy.WINDOW, V2, legacy.COACH),
        (UNKNOWN,),
        (UNKNOWN, V2),
        (V2, UNKNOWN),
        (legacy.WINDOW, UNKNOWN),
        (legacy.WINDOW, V2, UNKNOWN),
        (legacy.CART, UNKNOWN),
        (V2 + "=1",),
        ("--with-unknown",),
    ],
)
def test_repeated_conflicting_and_unknown_wrapper_flags_fail_before_configuration(cli, monkeypatch, prefix):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid wrapper arguments reached configuration")

    monkeypatch.setattr(launcher, "_configure", unexpected)
    monkeypatch.setattr(sys, "argv", ["launcher", *prefix, "ask", "synthetic"])
    with pytest.raises(SystemExit):
        launcher.main()
    assert not cli.events


@pytest.mark.parametrize(
    "adapter,mode",
    [
        (log_feedback, MODE),
        (cart_feedback, MODE),
        (endpoint_feedback, MODE),
        (coach_feedback, coach_feedback.MODE),
        (coach_feedback, "tool-errors-v3"),
        (coach_feedback, ""),
        (coach_feedback, False),
    ],
)
def test_only_the_explicit_v2_coach_can_receive_a_mode(cli, tmp_path, adapter, mode):
    with pytest.raises(SystemExit):
        launcher._configure(tmp_path, False, adapter=adapter, coach_mode=mode)
    assert not any(e[0] in ("check", "install", "run") for e in cli.events)


@pytest.mark.parametrize("failure", ["check", "install", "window", "legacy_logs", "module_path"])
def test_failed_v2_preflight_cannot_fall_back_to_a_plain_session(cli, tmp_path, monkeypatch, failure):
    _observe_v2(cli, monkeypatch, fail=failure)
    if failure == "window":

        def reject(logs):
            assert logs is cli.logs
            raise SystemExit("synthetic window rejection")

        monkeypatch.setattr(log_precision, "check_loaded", reject)
    elif failure == "legacy_logs":
        cli.tools.USE_LEGACY_KUBERNETES_LOGS = True
    elif failure == "module_path":
        cli.core.models.__file__ = str(tmp_path / "other" / "models.py")
    monkeypatch.setattr(sys, "argv", ["launcher", legacy.WINDOW, V2, "ask", "synthetic"])
    with pytest.raises(SystemExit):
        launcher.main()
    steps = [e[0] for e in cli.events if e[0] in ("check", "install", "run")]
    assert steps == {"check": ["check"], "install": ["check", "install"]}.get(failure, [])
