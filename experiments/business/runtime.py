"""Disposable process group for the three upstream services and simulated dependencies."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .upstream import CART, CHECKOUT, FRONTEND, local_only

EXE = ".exe" if os.name == "nt" else ""


def build(root: Path, *, timed=False, post_order=False, receipts=False, cart_trial=False,
          refusal_gate=False, journey=False, trace_journey=False, operation_log=None, trace_timing=False):
    if trace_timing and not timed:
        raise ValueError("Charge span capture requires the timing overlay")
    if sum((bool(timed), bool(post_order), bool(cart_trial), bool(refusal_gate), bool(journey))) > 1:
        raise ValueError("use one checkout overlay per sandbox")
    if receipts and not post_order:
        raise ValueError("receipt capture requires the post-order overlay")
    local_only(root)
    if (trace_journey or operation_log) and journey != "as_is":
        raise ValueError("HTTP observation requires the unmodified checkout variant")
    if trace_journey or trace_timing:
        from .rpc_capture import build_sink
        from .upstream import separate_collector
        for module in (FRONTEND, CHECKOUT):
            separate_collector(root / module)
        build_sink(root, test=True)
    if journey:
        from .journey import install
        install(root, journey, grade_spans=trace_journey, operation_log=operation_log)
    if refusal_gate:
        from .refusal import install
        install(root)
    if cart_trial:
        from .cart_commit import install
        install(root)
    if timed:
        from .timing_overlay import install
        install(root)
    if post_order:
        from .post_order import install
        install(root, receipts=receipts)
    for name, src, pkg in (("front", FRONTEND, "."), ("check", CHECKOUT, "."), ("fixture", CHECKOUT, "./fixture")):
        subprocess.run(
            ["go", "build", "-mod=readonly", "-buildvcs=false", "-o", root / (name + EXE), pkg],
            cwd=root / src, check=True, timeout=300,
        )
    subprocess.run(
        ["dotnet", "build", "--disable-build-servers", "-o", root / "cart"],
        cwd=root / CART, check=True, timeout=300,
        env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_GENERATE_ASPNET_CERTIFICATE": "false"},
    )


def offline_build(root: Path, *, post_order=False, receipts=False, cart_trial=False, refusal_gate=False,
                  journey=False, trace_journey=False, operation_log=None, timed=False, trace_timing=False):
    """Isolate the toolchain environment and keep build logs out of the JSON report."""
    config = root / "NuGet.Config"
    config.write_text(
        "<configuration><packageSources><clear /></packageSources></configuration>", encoding="ascii"
    )
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "TMPDIR",
        "APPDATA",
        "ProgramData",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramW6432",
        "GOPATH",
        "GOMODCACHE",
        "GOCACHE",
        "GOROOT",
        "CGO_ENABLED",
        "DOTNET_ROOT",
        "NUGET_PACKAGES",
    }
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    env.update(
        GOPROXY="off",
        GOSUMDB="off",
        GOWORK="off",
        GOENV="off",
        GOTOOLCHAIN="local",
        GOTELEMETRY="off",
        NuGetAudit="false",
        RestoreConfigFile=str(config),
        DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE="true",
    )
    code = (
        "from experiments.business.runtime import build; from pathlib import Path; import json, sys; "
        "build(Path(sys.argv[1]), **json.loads(sys.argv[2]))"
    )
    options = {
        "post_order": post_order, "receipts": receipts, "cart_trial": cart_trial,
        "timed": timed, "trace_timing": trace_timing,
        "refusal_gate": refusal_gate, "journey": journey, "trace_journey": trace_journey, "operation_log": operation_log,
    }
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code, str(root), json.dumps(options)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        check=False,
        timeout=1300,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if proc.returncode:
        raise RuntimeError("offline build failed, check the pinned sources, SDKs and dependency caches")


def _stop(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _start(stack, log, cwd, args, env, marker):
    stream = stack.enter_context(log.open("xb"))
    process = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stream,
                               stderr=subprocess.STDOUT, env=env)
    stack.callback(_stop, process)
    until = time.monotonic() + 25
    while process.poll() is None and time.monotonic() < until:
        if match := re.search(marker + r"(127\.0\.0\.1:\d+)", log.read_text(encoding="utf-8", errors="replace")):
            return match[1]
        time.sleep(0.05)
    raise RuntimeError(f"{log.stem} did not start (exit {process.poll()}); check SDK and runtime dependencies")


@contextmanager
def services(root: Path, control: Path, events: Path, *, amounts: bool = False, timed: bool = False,
             traced: bool = False, trace_journey: bool = False):
    if traced and trace_journey:
        raise ValueError("choose one span projection per sandbox")
    if amounts and timed:
        raise ValueError("use one measurement mode per sandbox")
    # Never inherit cloud credentials, Redis / SQL configuration, HTTP proxies or cluster addresses.
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "DOTNET_ROOT"}
    base = {k: os.environ[k] for k in allowed if k in os.environ}
    with ExitStack() as stack:
        sandbox = {**base, "BOUTIQUE_PROBE_CONTROL": str(control), "PORT": "0"}
        cart = _start(stack, root / "cart.log", root / "cart",
                      [shutil.which("dotnet") or "dotnet", "cartservice.dll", "--urls", "http://127.0.0.1:0"],
                      sandbox, r"http://")
        amount_config = {"BOUTIQUE_AMOUNT_LAB": "1"} if amounts else {}
        timing = {"BOUTIQUE_TIMING_DIR": str(root)} if timed else {}
        fake = _start(stack, root / "fixture.log", root, [root / ("fixture" + EXE), events, cart.split(":")[1]],
                      {**base, **amount_config, **timing}, "ready ")
        deps = "CART CURRENCY PRODUCT_CATALOG SHIPPING EMAIL PAYMENT AD RECOMMENDATION SHOPPING_ASSISTANT"
        links = {f"{name}_SERVICE_ADDR": fake for name in deps.split()}
        front_trace, checkout_trace = {}, {}
        if traced or trace_journey:
            mode = ["--http"] if trace_journey else []
            address = _start(stack, root / "rpcsink.log", root,
                             [root / ("rpcsink" + EXE), root / "spans.jsonl", *mode], base, "ready ")
            trace = {"ENABLE_TRACING": "1", "COLLECTOR_SERVICE_ADDR": address, "OTEL_BSP_SCHEDULE_DELAY": "80"}
            front_trace = {**trace, "OTEL_SERVICE_NAME": "frontend"}
            checkout_trace = {**trace, "OTEL_SERVICE_NAME": "checkoutservice"}
        checkout = _start(stack, root / "checkout.log", root, [root / ("check" + EXE)],
                          {**sandbox, **links, **timing, **checkout_trace}, "starting to listen on tcp: .*?")
        front = _start(stack, root / "front.log", root / FRONTEND, [root / ("front" + EXE)],
                       {**(sandbox if amounts else base), **links, **front_trace, "CHECKOUT_SERVICE_ADDR": checkout}, "ready ")
        yield "http://" + front
