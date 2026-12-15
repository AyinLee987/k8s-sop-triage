"""Only local data and Python module stubs. Also check the pinned functions with --compare."""

import json
import sys
from datetime import datetime
from decimal import Decimal
from types import ModuleType, SimpleNamespace

import pytest

from scripts import holmes_log_ms as launcher
from triage import log_precision as precision


def millis(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


@pytest.mark.parametrize(
    "start,end",
    [
        ("-300", None),
        ("2025-01-01T00:00:00.543Z", "0"),
        (1735689600, 1735689610),
        ("2025-01-01T00:00:00.500", "2025-01-01T00:00:01.830"),
        ("2025-01-01T00:00:00Z", "2025-01-01T00:00:01Z"),
        ("2025-01-01T00:00:00.300Z", "now"),
        (None, None),
    ],
)
def test_untouched_cases_forward_to_upstream_exactly_once(start, end):
    calls = []

    def original(a, b, c):
        calls.append((a, b, c))
        return (330, 331)

    fn = precision.adapt(original, lambda _: pytest.fail("unexpected conversion"))
    assert fn(start=start, end=end, default_time_span_seconds=3600) == (330, 331)
    assert calls == [(start, end, 3600)]


@pytest.mark.parametrize("reverse", [True, False])
def test_fractional_seconds_and_zone_are_preserved(reverse):
    points = ("2025-01-01T08:00:00.500+08:00", "2025-01-01T00:00:00.830000Z")
    fn = precision.adapt(lambda *_: (0, 0), millis)
    start, end = fn(*(reversed(points) if reverse else points), 3600)
    assert (start * 1000, end * 1000) == (1735689600500, 1735689600830)
    assert isinstance(end, Decimal)


def test_bad_timestamp_should_not_bypass_original():
    def reject(*args):
        raise ValueError("bad timestamp")

    fn = precision.adapt(reject, lambda _: 0)
    with pytest.raises(ValueError, match="bad timestamp"):
        fn("2025-02-31T01:01:01.333Z", "2025-03-01T01:01:01Z", 3600)


@pytest.mark.parametrize("fault", [None, "legacy", "path", "function", "binding"])
def test_change_is_scoped_to_verified_module_in_same_process(monkeypatch, tmp_path, fault):
    monkeypatch.setattr(launcher, "installed_root", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", ["child", "ask", "synthetic"])

    def make(name):
        mod = ModuleType(name)
        monkeypatch.setitem(sys.modules, name, mod)
        if "." in name:
            base, attr = name.rsplit(".", 1)
            setattr(sys.modules[base], attr, mod)
        return mod

    make("holmes")
    main = make("holmes.main")
    make("holmes.plugins")
    tools = make("holmes.plugins.toolsets")
    tools.USE_LEGACY_KUBERNETES_LOGS = fault == "legacy"
    logs = make("holmes.plugins.toolsets.kubernetes_logs")
    utils = make("holmes.plugins.toolsets.utils")
    make("holmes.plugins.toolsets.logging_utils")
    api = make("holmes.plugins.toolsets.logging_utils.logging_api")
    for mod, name in ((logs, "kubernetes_logs.py"), (utils, "utils.py"), (api, "logging_utils/logging_api.py")):
        mod.__file__ = str(tmp_path / "holmes/plugins/toolsets" / name)
    if fault == "path":
        logs.__file__ = str(tmp_path / "unverified.py")
    original = lambda *_: (0, 0)
    utils.process_timestamps_to_int = logs.process_timestamps_to_int = original
    utils.to_unix_ms = logs.to_unix_ms = millis
    if fault == "function":
        logs.to_unix_ms = None
    logs.StructuredLog = logs.FetchPodLogsParams = SimpleNamespace

    def fake_filter(lines, params):
        return [lines[1]], 1

    logs.filter_logs = type(millis)(fake_filter.__code__, {} if fault == "binding" else vars(logs))

    def run():
        assert sys.argv == ["holmes", "ask", "synthetic"]
        assert utils.process_timestamps_to_int is original
        start, end = logs.process_timestamps_to_int("2025-01-01T00:00:00.5Z", "2025-01-01T00:00:00.83Z", 3600)
        assert (end - start) * 1000 == 330
        return 9

    main.run = run
    if fault:
        with pytest.raises((SystemExit, ValueError)):
            launcher.main()
    else:
        assert launcher.main() == 9


def test_narrowing_region_cannot_change_the_request_or_clocks():
    trace = '{"start_time":"2025-01-01T00:00:00.123Z","end_time":"2025-01-01T00:00:01.234Z"}'
    params = json.loads(trace)
    a, b = precision.adapt(lambda *_: (0, 0), millis)(params["start_time"], params["end_time"], 1)
    assert (b - a) * 1000 == 1111
    assert params == json.loads(trace)


def test_real_filter_check_rejects_silent_fallback_to_integer_seconds():
    fake = SimpleNamespace(
        FetchPodLogsParams=SimpleNamespace,
        StructuredLog=SimpleNamespace,
        filter_logs=lambda lines, params: ([lines[0]], 1),
    )
    with pytest.raises(ValueError, match="unexpected loaded"):
        precision.check_loaded(fake)
