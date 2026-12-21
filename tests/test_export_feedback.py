"""Verify the sandbox collector exception stays separate from business traffic."""

import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from experiments.business import export_feedback as check
from experiments.business import journey, rpc_capture, runtime, timing_overlay, upstream


def _module(folder):
    folder.mkdir(parents=True)
    s = "svc." if folder.name == "frontend" else ""
    collector = f"mustConnGRPC(ctx, &{s}collectorConn, {s}collectorAddr)"
    business = f"mustConnGRPC(ctx, &{s}cartSvcConn, {s}cartSvcAddr)"
    main = folder / "main.go"
    main.write_text(collector + "\n" + business + "\n", encoding="utf8")
    return main, collector, business


@pytest.mark.parametrize("module", check._TARGETS)
def test_only_data_plane_keeps_the_interceptors(tmp_path, module):
    folder = tmp_path / module
    main, call, business = _module(folder)
    upstream.separate_collector(folder)
    assert main.read_text(encoding="utf8").splitlines() == [
        call.replace("mustConnGRPC", "mustConnCollector"),
        business,
    ]
    helper = (folder / "collector_conn.go").read_text(encoding="utf8")
    assert "grpc.DialContext" in helper and "Interceptor" not in helper
    with pytest.raises(ValueError):
        upstream.separate_collector(folder)


@pytest.mark.parametrize("copies", [0, 2])
def test_drifted_site_cannot_patch_another_call(tmp_path, copies):
    folder = tmp_path / upstream.CHECKOUT
    main, call, business = _module(folder)
    main.write_text((call + "\n") * copies + business, encoding="utf8")
    before = main.read_bytes()
    with pytest.raises(ValueError):
        upstream.separate_collector(folder)
    assert main.read_bytes() == before and not (folder / "collector_conn.go").exists()


@pytest.mark.parametrize("mode", ["normal", "timed", "journey", "trace_timing", "trace_journey"])
def test_runtime_installs_only_for_traced_builds(tmp_path, monkeypatch, mode):
    for module in check._TARGETS:
        _module(tmp_path / module)
    trace = mode.startswith("trace")
    built = []
    monkeypatch.setattr(runtime, "local_only", lambda *_: None)
    monkeypatch.setattr(journey, "install", lambda *x, **kw: None)
    monkeypatch.setattr(timing_overlay, "install", lambda *x: None)
    monkeypatch.setattr(rpc_capture, "build_sink", lambda *x, **kw: built.append("sink"))

    def compile_check(*args, **kwargs):
        for module in check._TARGETS:
            assert (tmp_path / module / "collector_conn.go").is_file() is trace
        built.append("service")

    monkeypatch.setattr(runtime.subprocess, "run", compile_check)
    runtime.build(
        tmp_path,
        timed=mode in ("timed", "trace_timing"),
        journey="as_is" if "journey" in mode else False,
        trace_timing=mode == "trace_timing",
        trace_journey=mode == "trace_journey",
    )
    assert built == (["sink"] if trace else []) + ["service"] * 4


def _report(separate=False, timer=False):
    n = 1 if separate else (5 if timer else 4)
    return {
        "samples": [n] if timer else [min(i, n) for i in range(1, 5)],
        "business_delivered": 1,
        "shutdown_extra": int(not separate),
        "export_spans_delivered": 0 if separate else n,
        "export_spans_seen": 0 if separate else n + 1,
        "verified_headers": 0 if separate else n + 1,
    }


@pytest.mark.parametrize("timer", [False, True])
def test_all_four_processes_and_fixed_clock_settings(tmp_path, monkeypatch, timer):
    source = tmp_path / "source"
    lock = {}
    for module in check._TARGETS:
        path, _, _ = _module(source / module)
        lock[path.relative_to(source).as_posix()] = sha256(path.read_bytes()).hexdigest()
    metadata = source / upstream.FRONTEND / "deployment_details.go"
    metadata.write_text("go loadDeploymentDetails()", encoding="utf8")
    lock[metadata.relative_to(source).as_posix()] = sha256(metadata.read_bytes()).hexdigest()
    monkeypatch.setattr(upstream, "LOCK", lock)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "not-passed")
    monkeypatch.setenv("COLLECTOR_SERVICE_ADDR", "not-passed")
    calls = []

    def fake(cmd, *, cwd, env, **kw):
        assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in env and "COLLECTOR_SERVICE_ADDR" not in env
        assert env["GOPROXY"] == "off" and env["OTEL_BSP_SCHEDULE_DELAY"] == ("80" if timer else "60000")
        assert "-count=1" in cmd and "-timeout=15s" in cmd
        separate = (cwd / "collector_conn.go").exists()
        calls.append(cwd)
        test = (cwd / "export_feedback_test.go").read_text(encoding="utf8")
        assert "// BOOTSTRAP" not in test and "initTracing(" in test
        events = [
            {
                "Test": check._TEST,
                "Action": "output",
                "Output": "EXPORT_FEEDBACK " + json.dumps(_report(separate, timer)) + "\n",
            },
            {"Test": check._TEST, "Action": "pass"},
        ]
        return SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, events)).encode())

    monkeypatch.setattr(check.subprocess, "run", fake)
    assert set(check.run(source, timer=timer)["services"]) == {"frontend", "checkoutservice"}
    assert len(set(calls)) == 4 and not any(p.exists() for p in calls)
    assert all(sha256((source / k).read_bytes()).hexdigest() == v for k, v in lock.items())


@pytest.mark.parametrize(
    "bad",
    [
        {"business_delivered": 0},
        {"business_delivered": True},
        {"export_spans_seen": 9},
        {"verified_headers": 4},
        {"shutdown_extra": 2},
        {"samples": [1, 1, 2, 4]},
        {"samples": [1, 2, 3, 4, 4]},
        {"id": "data"},
        {"export_spans_delivered": -1},
    ],
)
def test_no_claim_from_unverified_counts(bad):
    with pytest.raises(ValueError):
        check.verify({**_report(), **bad}, separate=False, timer=False)


def test_solution_requires_no_successor_and_a_real_business_export():
    check.verify(_report(True), separate=True, timer=False)
    for report in [_report(), {**_report(True), "samples": [0, 0, 0, 1]}]:
        with pytest.raises(ValueError):
            check.verify(report, separate=True, timer=False)
    with pytest.raises(ValueError):
        check.verify(_report(True, True), separate=False, timer=True)
