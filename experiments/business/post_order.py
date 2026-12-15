"""Which checkout HTTP 500s happened after the simulated charge? Local sandbox only."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.business_probe import DEFAULT_PRODUCT, MAX_BYTES, _Page, _target, run_once
from triage.holmes_io import parse_object

from . import runtime, upstream

ERRORS = {"P01": "shipping quote failure", "P02": "shipping error", "P03": "could not retrieve currencies"}
RECEIPTS = {"R01": "failed to charge card", "R02": "failed to charge card"}
FAILURES = {**ERRORS, **RECEIPTS}
ITEMS_REMAIN = {"P01", "P02", *RECEIPTS}


def install(root: Path, *, receipts=False):
    """Only touch the disposable copy, after upstream.local_only and before compilation."""
    checkout = root / upstream.CHECKOUT
    front = root / upstream.FRONTEND
    fixture = checkout / "fixture"
    overlay = upstream.HERE / "overlay"
    if (
        'fmt.Sprintf("127.0.0.1:%s", port)' not in (checkout / "main.go").read_text(encoding="utf-8")
        or (fixture / "main.go").read_bytes() != (overlay / "fixture.go").read_bytes()
    ):
        raise ValueError("expected a fresh loopback-only sandbox")
    for folder in (checkout, front):
        shutil.copyfile(overlay / "post_order_mark.go", folder / "post_order_mark.go")
    # Only the checkout path carries the marker. The initial cart and the later GET must still work.
    upstream._replace(
        checkout / "main.go",
        "prep, err := cs.prepareOrderItemsAndShippingQuoteFromCart(",
        "ctx = postOrderProbe(ctx, req.UserId)\n\tprep, err := cs.prepareOrderItemsAndShippingQuoteFromCart(",
    )
    upstream._replace(
        front / "handlers.go",
        "order.GetOrder().GetItems()\n",
        "order.GetOrder().GetItems()\n\tr = r.WithContext(postOrderProbe(r.Context(), sessionID(r)))\n",
    )
    shutil.copyfile(overlay / "post_order_fixture.go", fixture / "post_order_fixture.go")
    shutil.copyfile(overlay / "guard.go", fixture / "guard.go")
    # Only the interceptor can see the final result after suppressing a successful response.
    if receipts:
        upstream._replace(fixture / "main.go", 'f.record("paymentservice.Charge", "", -1, nil)', "")
    # The fixture's working directory is the disposable root, never the project directory.
    upstream._replace(
        fixture / "main.go",
        "srv := grpc.NewServer()",
        'if err := os.Setenv("BOUTIQUE_PROBE_CONTROL", "probe.control"); err != nil {log.Fatal(err)}\n'
        + ("\topenReceipts()\n" if receipts else "")
        + "\tsrv := grpc.NewServer(grpc.UnaryInterceptor(f.postOrder))",
    )


def _rows(path, offset, *, pending=False):
    with path.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(1 << 20)
    if len(data) == 1 << 20:
        raise RuntimeError("unexpected sandbox log volume")
    if not data.endswith(b"\n"):
        if pending:
            return []
        raise RuntimeError("incomplete fixture events")
    return [parse_object(line) for line in data.splitlines()]


def _frontend_events(path, offset, case):
    deadline = time.monotonic() + 2
    while True:
        rows = [r for r in _rows(path, offset, pending=True) if r.get("http.req.path") == "/cart/checkout"]
        if any(r.get("message") == "request complete" for r in rows):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("missing checkout completion")
        time.sleep(0.01)
    expected = ["request started", "placing order"]
    if case in ("P00", "P03"):
        expected.append("order placed")
    if case in FAILURES:
        expected.append("request error")
    expected.append("request complete")
    request, session = rows[0].get("http.req.id"), rows[0].get("session")
    if (
        not isinstance(request, str)
        or not request.strip()
        or not isinstance(session, str)
        or not re.fullmatch(r"b05e0001-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", session or "")
        or any(
            (r.get("http.req.id"), r.get("session"), r.get("http.req.method")) != (request, session, "POST")
            for r in rows
        )
        or [r.get("message") for r in rows] != expected
        or type(rows[-1].get("http.resp.status")) is not int
        or rows[-1].get("http.resp.status") != (500 if case in FAILURES else 200)
        or (case in FAILURES and FAILURES[case] not in rows[-2].get("error", ""))
    ):
        raise RuntimeError("checkout log sequence or request identity mismatch")
    return session, [r["message"] for r in rows]


def _frontend(path, offset, case):
    session, messages = _frontend_events(path, offset, case)
    return session, "order placed" in messages


def _read_cart(port, session):
    """Read once after an error. No redirect following, no retry and no replay of checkout."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/cart", headers={"Cookie": f"shop_session-id={session}; shop_currency=USD"})
        response = conn.getresponse()
        body = response.read(MAX_BYTES + 1)
        if response.status != 200 or len(body) > MAX_BYTES or response.length:
            raise RuntimeError("unavailable cart after checkout")
        html = body.decode("utf-8")
        if re.findall(r"\bsession-id:\s*([0-9a-f-]+)", html) != [session]:
            raise RuntimeError("cart session changed")
        return _Page(html).cart()
    finally:
        conn.close()


def _verify_rpc(case, records, used):
    """Exact single-session cart reads, original business events and three extra tagged RPCs."""
    if case not in ("P00", *FAILURES):
        raise ValueError("unknown control")
    session = records[0].get("session") if records else None
    if type(session) is not int or session <= 0 or session in used:
        raise RuntimeError("missing or reused fixture session")

    def event(method, lines=None, fail=False, tagged=True):
        item = {"method": method, "status": "Unavailable" if fail else "OK"}
        if tagged:
            item["session"] = session
        if lines is not None:
            item["lines"] = lines
        return item

    def cart(lines):
        return event("cartservice.GetCart", lines)

    expected = [
        cart(0),
        event("cartservice.AddItem"),
        cart(1),
        cart(1),
        event("shippingservice.GetQuote", fail=case == "P01"),
    ]
    if case != "P01":
        expected.append(event("paymentservice.Charge", fail=case in RECEIPTS, tagged=False))
    if case != "P01" and case not in RECEIPTS:
        expected.append(event("shippingservice.ShipOrder", fail=case == "P02"))
    if case in ("P00", "P03"):
        expected.extend(
            [
                event("cartservice.EmptyCart"),
                event("emailservice.SendOrderConfirmation", tagged=False),
                event("currencyservice.GetSupportedCurrencies", fail=case == "P03"),
            ]
        )
    expected.append(cart(int(case in ITEMS_REMAIN)))
    if records != expected or any(type(r.get(k, 0)) is not int for r in records for k in ("session", "lines")):
        raise RuntimeError("unexpected fixture RPC sequence")
    used.add(session)
    return [{k: v for k, v in row.items() if k != "session"} for row in records]


def _receipts(path, offset, session, case):
    """Read only the closed interval after this request. Never infer posting from RPC status."""
    end = path.stat().st_size
    if type(offset) is not int or not 0 <= offset <= end or case not in ("P00", *FAILURES):
        raise RuntimeError("invalid capture")
    rows = [] if end == offset else _rows(path, offset)
    expected = [] if case == "P01" else ["received"] if case == "R01" else ["received", "posted"]
    if rows != [{"session": session, "event": val} for val in expected] or any(
        type(r["session"]) is not int for r in rows
    ):
        raise RuntimeError("unexpected receipt sequence or identity")
    return [r["event"] for r in rows]


def exercise(url: str, control: Path, events: Path, *, receipts=False) -> dict:
    host, port = _target(url, sandbox=True)
    front = events.parent / "front.log"
    if (
        host != "127.0.0.1"
        or control != events.parent / "probe.control"
        or control.exists()
        or control.is_symlink()
        or not front.is_file()
    ):
        raise ValueError("expected a fresh local sandbox")
    used = set()
    ledger = events.parent / "receipts.jsonl"
    if receipts and (not ledger.is_file() or ledger.is_symlink() or ledger.stat().st_size):
        raise ValueError("expected a new receipt capture")

    def observe(case):
        fs, rs = front.stat().st_size, events.stat().st_size
        offset = ledger.stat().st_size if receipts else None
        probe = run_once(url, sandbox=True)
        failure = case in FAILURES
        expected = ("failed", "checkout", "unexpected_http", 500) if failure else ("ok", "done", "", 200)
        remaining = "unknown" if failure else "pass"
        if (
            probe.checkout_unconfirmed != failure
            or (probe.status, probe.stage, probe.reason, probe.http_status) != expected
            or probe.checks != {"cart_contents": "pass", "display_total": remaining, "cart_cleared": remaining}
        ):
            raise RuntimeError("unexpected synthetic checkout observation")
        if receipts:
            session, messages = _frontend_events(front, fs, case)
        else:
            session, placed = _frontend(front, fs, case)
        if failure and _read_cart(port, session) != ([(DEFAULT_PRODUCT, 2)] if case in ITEMS_REMAIN else []):
            raise RuntimeError("cart contents do not match transaction stage")
        records = _rows(events, rs)
        rpc = _verify_rpc(case, records, used)
        if receipts:
            return {
                "http_status": probe.http_status,
                "frontend": messages,
                "cart_lines_after": rpc[-1]["lines"],
                "rpc": rpc,
                "receipts": _receipts(ledger, offset, records[0]["session"], case),
            }
        return {
            "checkout_unconfirmed": probe.checkout_unconfirmed,
            "http_status": probe.http_status,
            "probe_status": probe.status,
            "order_placed": placed,
            "charge_count": sum(r["method"] == "paymentservice.Charge" for r in rpc),
            "cart_lines_after": rpc[-1]["lines"],
            "rpc": rpc,
        }

    def armed(case, expired=False):
        with control.open("x", encoding="ascii") as stream:
            stream.write(f"{case} {int(time.time()) - (61 if expired else 0)}")
        try:
            return observe("P00" if expired else case)
        finally:
            control.unlink(missing_ok=True)

    cases = {"P00": observe("P00")}
    controls = FAILURES if receipts else ERRORS
    for key in controls:
        cases[key] = armed(key)
        observe("P00")
        armed(key, expired=True)
    return {"cases": cases, "orders": len(used), "recoveries": len(controls), "expired_controls": len(controls)}


def _build(root: Path, *, receipts=False):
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
        "from experiments.business.runtime import build; from pathlib import Path; import sys; "
        "build(Path(sys.argv[1]), post_order=True, receipts=sys.argv[2] == '1')"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code, str(root), "1" if receipts else "0"],
        cwd=upstream.HERE.parents[1],
        env=env,
        check=False,
        timeout=1300,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if proc.returncode:
        raise RuntimeError("offline build failed, check the pinned sources, SDKs and dependency caches")


def verify(source: Path, *, receipts=False) -> dict:
    """Build only from pinned sources and local dependency caches, with no external RPCs."""
    source = Path(source).resolve(strict=True)
    with TemporaryDirectory(prefix="boutique-post-order-") as d:
        root = Path(d).resolve() / "lab"
        upstream.copy_sources(root, source)
        _build(root, receipts=receipts)
        control, events = root / "probe.control", root / "events.jsonl"
        with runtime.services(root, control, events) as url:
            return exercise(url, control, events, receipts=receipts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument(
        "--receipts", action="store_true", help="compare errors before and after a simulated posting"
    )
    args = parser.parse_args()
    print(json.dumps(verify(args.source, receipts=args.receipts), indent=2))
