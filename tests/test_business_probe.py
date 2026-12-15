"""Exercise the probe against a loopback HTTP server. No kubectl, external services or secrets."""
from __future__ import annotations

import json
import runpy
import subprocess
import sys
import uuid
from http.client import HTTPConnection, HTTPResponse, IncompleteRead
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
import yaml

from scripts.business_probe import main, metrics_server
from triage.business_probe import CHECKS, MAX_BYTES, ProbeMetrics, ProbeResult, run_once

ROOT = Path(__file__).resolve().parents[1]
EMPTY = '<section class="empty-cart-section"><h3>Your shopping cart is empty!</h3></section>'
CART = """
<div class="row cart-summary-item-row">
  <div><a><img src="./item.jpg" /></a></div>
  <div><div>SKU #OLJCESPC7Z</div><div>Quantity: 2</div><strong>$11.50</strong></div>
</div>
<div class="row cart-summary-total-row"><div>Total</div><div>$12.34</div></div>
<div class="recommendations">SKU #OLJCESPC7Z Quantity: 9 Total $21.55</div>
"""
ORDER = """
<section class="container order-complete-section">
    <div><h3>Your order is complete!</h3></div>
    <div><div>Total Paid</div><div>$12.34</div></div>
</section>
"""
PATHS = ["GET /cart", "POST /cart", "GET /cart", "POST /cart/checkout", "GET /cart"]


@pytest.fixture()
def store():
    class Shop(BaseHTTPRequestHandler):
        def do_GET(self):
            n = len(self.server.calls) % 5
            cookies = SimpleCookie(self.headers.get("Cookie"))
            form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("ascii"))
            session = cookies["shop_session-id"].value
            self.server.calls.append((f"{self.command} {self.path}", session, cookies["shop_currency"].value, form))
            status, html = self.server.steps[n]
            if status == 0:
                return  # No response, simulating a lost checkout reply.
            self.send_response(status)
            if status == 302:
                self.send_header("Location", self.server.redirect)
            footer = f'<footer>{self.server.demo} session-id: {session} — </footer>'
            if n == self.server.switch_at:
                footer = footer.replace(session, str(uuid.uuid4()))
            content = (html + footer).encode("utf8")
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            if status != 302:
                try:
                    self.wfile.write(content)
                except OSError:
                    pass  # The client discards oversized documents and HTTP errors.

        do_POST = do_GET

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Shop) as server:
        server.calls = []
        server.steps = [(200, EMPTY), (302, ""), (200, CART), (200, ORDER), (200, EMPTY)]
        server.redirect = "/cart"
        server.demo = "hosted for demo purposes only"
        server.switch_at = -1
        server.url = f"http://127.0.0.1:{server.server_port}"
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def test_duration_preserves_short_successful_run(store, monkeypatch):
    ticks = iter([4.0, 4.006127])
    clock = SimpleNamespace(monotonic=lambda: 4.0, perf_counter=lambda: next(ticks))
    monkeypatch.setattr("triage.business_probe.time", clock)
    result = run_once(store.url, sandbox=True)
    assert result.status == "ok" and result.duration_seconds == 0.006127


def test_happy_path_isolated_sessions_do_not_use_proxies_or_follow_redirects(store, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    for _ in range(2):
        result = run_once(store.url, sandbox=True)
        assert result.status == "ok" and result.stage == "done"
        assert result.checks == dict.fromkeys(CHECKS, "pass")
        batch = store.calls[-5:]
        assert [c[0] for c in batch] == PATHS
        assert len({c[1] for c in batch}) == 1
        assert batch[0][1].startswith("b05e0001-") and uuid.UUID(batch[0][1]).version == 4
        assert all(c[2] == "USD" for c in batch)
        assert batch[1][3] == {"quantity": ["2"], "product_id": ["OLJCESPC7Z"]}
        assert {"email", "street_address", "credit_card_number", "credit_card_expiration_month",
                "credit_card_expiration_year", "credit_card_cvv", "country", "city", "state",
                "zip_code"} == set(batch[3][3])
        assert batch[0][1] not in json.dumps(result.as_dict())
    assert store.calls[0][1] != store.calls[5][1]


@pytest.mark.parametrize("step,reply,status,stage,check,state", [
    (0, (200, CART), "unknown", "initial_cart", "cart_contents", "unknown"),
    (0, (200, "x" * MAX_BYTES), "unknown", "initial_cart", "cart_contents", "unknown"),
    (1, (500, ""), "failed", "add", "cart_contents", "unknown"),
    (2, (200, EMPTY), "violation", "verify_items", "cart_contents", "fail"),
    (2, (200, CART.replace("Quantity: 2", "Quantity: 1")), "violation", "verify_items", "cart_contents", "fail"),
    (2, (200, CART.replace("OLJCESPC7Z", "0PUK6V6EV0")), "violation", "verify_items", "cart_contents", "fail"),
    (2, (200, CART.replace("Quantity:", "Count:")), "unknown", "verify_items", "cart_contents", "unknown"),
    (3, (0, ""), "failed", "checkout", "cart_cleared", "unknown"),
    (3, (503, "secret"), "failed", "checkout", "cart_cleared", "unknown"),
    (3, (200, "<h1>OK</h1>"), "unknown", "checkout", "cart_cleared", "unknown"),
    (3, (200, ORDER.replace("12.34", "21.34")), "violation", "done", "display_total", "fail"),
    (3, (200, ORDER.replace("12.34", "12.340")), "unknown", "done", "display_total", "unknown"),
    (4, (200, CART), "violation", "done", "cart_cleared", "fail"),
    (4, (200, EMPTY + CART), "unknown", "verify_empty", "cart_cleared", "unknown"),
    (4, (200, EMPTY[:-10]), "unknown", "verify_empty", "cart_cleared", "unknown"),
    (4, (200, "<script>Your shopping cart is empty!</script>"), "unknown", "verify_empty", "cart_cleared", "unknown"),
    (4, (500, ""), "failed", "verify_empty", "cart_cleared", "unknown"),
])
def test_result_classification(store, step, reply, status, stage, check, state):
    store.steps[step] = reply
    result = run_once(store.url, sandbox=True)
    assert result.status == status
    assert result.stage == stage
    assert result.checks[check] == state
    assert result.checkout_unconfirmed == (stage == "checkout")
    assert len(store.calls) == (5 if stage == "done" else step + 1)
    assert "secret" not in str(result)


def test_changed_session_does_not_look_empty(store):
    store.switch_at = 4
    result = run_once(store.url, sandbox=True)
    assert result.status == "unknown" and result.checks["cart_cleared"] == "unknown"
    assert not result.checkout_unconfirmed


@pytest.mark.parametrize("code", [0, 204, 302, 408, 422, 499, 500, 503])
def test_checkout_failure_cautions_once_except_pinned_form_rejection(store, capsys, code):
    store.steps[3] = (code, "do-not-export")
    assert main(["--sandbox", "--base-url", store.url]) == 2
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert report["status"] == "failed" and report["stage"] == "checkout"
    assert report["http_status"] == (code or None)
    assert [c[0] for c in store.calls] == PATHS[:4]  # never retry or follow an order redirect
    if code == 422:
        assert "checkout_unconfirmed" not in report and "advice" not in report
    else:
        assert report["checkout_unconfirmed"] is True and "切勿重发" in report["advice"]
    for secret in ("do-not-export", store.calls[0][1], "credit_card", "cart_cents", "receipt_cents"):
        assert secret not in raw


@pytest.mark.parametrize("exc", [TimeoutError(), IncompleteRead(b"partial")])
def test_200_header_cannot_confirm_an_interrupted_order(store, monkeypatch, exc):
    read = HTTPResponse.read

    def lose_checkout_body(response, *args, **kwargs):
        body = read(response, *args, **kwargs)
        if store.calls[-1][0] == PATHS[3]:
            raise exc
        return body

    monkeypatch.setattr(HTTPResponse, "read", lose_checkout_body)
    outcome = run_once(store.url, sandbox=True)
    assert outcome.checkout_unconfirmed and outcome.reason == "transport"
    assert outcome.http_status == 200 and outcome.status == "failed"
    assert [c[0] for c in store.calls] == PATHS[:4]


def test_confirmation_for_a_different_session_is_uncertain(store, capsys):
    store.switch_at = 3
    assert main(["--sandbox", "--base-url", store.url]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "unknown" and report["checkout_unconfirmed"] is True
    assert [c[0] for c in store.calls] == PATHS[:4]


def test_demo_footer_required_before_posting(store):
    store.demo = "not a test shop"
    assert run_once(store.url, sandbox=True).status == "unknown"
    assert len(store.calls) == 1


def test_forbid_redirect_location_override(store):
    store.redirect = "http://127.0.0.1:1/cart"
    assert run_once(store.url, sandbox=True).status == "failed"
    assert len(store.calls) == 2


def test_unobservable_postcheckout_does_not_erase_total_violation(store):
    store.steps[3] = (200, ORDER.replace("12.34", "13.34"))
    store.steps[4] = (502, "")
    result = run_once(store.url, sandbox=True)
    assert result.status == "violation"
    assert not result.checkout_unconfirmed
    assert result.reason == "unexpected_http" and result.http_status == 502
    assert result.checks == {"cart_contents": "pass", "display_total": "fail", "cart_cleared": "unknown"}


@pytest.mark.parametrize("base", [
    "https://example.org", "http://127.0.0.1:8080@evil.test", "http://127.0.0.1:8080?send=1",
    "http://127.0.0.1:0", "http://127.0.0.1:65536", "http://frontend.boutique.svc.cluster.local.evil",
    "http://frontend.boutique.svc.cluster.local/checkout", "http://[::]:90", "http://127.0.0.1:8080\n",
])
def test_only_explicit_sandbox_origins(base):
    with pytest.raises(ValueError):
        run_once(base, sandbox=True)


def test_bad_settings_never_contact_shop(store):
    for args in ({}, {"sandbox": 1}, {"sandbox": True, "product_id": "arbitrary"},
                 {"sandbox": True, "quantity": 11}, {"sandbox": True, "timeout": float("nan")}):
        with pytest.raises(ValueError):
            run_once(store.url, **args)
    with pytest.raises(SystemExit):
        main(["--base-url", store.url])
    assert not store.calls


def test_cli_exit_and_redaction(store, capsys):
    store.steps[-1] = (200, CART)
    assert main(["--base-url", store.url, "--sandbox"]) == 1
    output = capsys.readouterr().out
    assert json.loads(output)["checks"]["cart_cleared"] == "fail"
    for secret in (store.calls[0][1], "probe@example", "credit_card", "42424242", "SKU", "OLJCESPC7Z"):
        assert secret not in output


def test_unconfirmed_checkout_metrics_are_distinct_from_this_attempt(monkeypatch):
    metrics = ProbeMetrics()
    ticks = iter([100, 100, 160, 220])
    monkeypatch.setattr("triage.business_probe.time", SimpleNamespace(time=lambda: next(ticks)))
    checks = dict.fromkeys(CHECKS, "unknown")
    checks["cart_contents"] = "pass"
    lost = ProbeResult("failed", "checkout", checks, "transport", None, 0.1)
    rejected = ProbeResult("failed", "checkout", checks, "unexpected_http", 422, 0.1)
    passed = ProbeResult("ok", "done", dict.fromkeys(CHECKS, "pass"), "", 200, 0.1)

    def verify(count, last, current):
        lines = metrics.render().decode("ascii").splitlines()
        assert f"boutique_probe_checkout_unconfirmed_total {count}" in lines
        assert f"boutique_probe_last_checkout_unconfirmed_seconds {last}" in lines
        if current is None:
            assert not any(s.startswith("boutique_probe_last_checkout_unconfirmed ") for s in lines)
        else:
            assert f"boutique_probe_last_checkout_unconfirmed {current}" in lines

    verify(0, 0, None)
    metrics.record(lost)
    verify(1, 100, 1)
    metrics.record(rejected)
    verify(1, 100, 0)
    metrics.record(passed)
    verify(1, 100, 0)
    metrics.record(lost)
    verify(2, 220, 1)
    metrics = ProbeMetrics()
    verify(0, 0, None)


def test_metrics_do_not_order_and_clear_obsolete_state(store):
    metrics = ProbeMetrics()
    first = metrics.render()
    assert b"boutique_probe_last_check{" not in first
    store.steps[4] = (200, CART)
    metrics.record(run_once(store.url, sandbox=True))
    with metrics_server(("127.0.0.1", 0), metrics) as server:
        def fetch(path):
            client = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            client.request("GET", path)
            response = client.getresponse()
            body = response.read()
            client.close()
            return response.status, body

        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            status, body = fetch("/metrics")
            assert status == 200
            assert b'boutique_probe_last_check{check="cart_cleared",state="fail"} 1' in body
            assert b'boutique_probe_last_status{status="violation"} 1' in body
            assert fetch("/metrics")[1] == body
            assert fetch("/order")[0] == 404
            assert len(store.calls) == 5
            store.steps[4] = (200, EMPTY)
            metrics.record(run_once(store.url, sandbox=True))
            server.snapshot = metrics.render()
            _, recovered = fetch("/metrics")
            assert b'boutique_probe_last_check{check="cart_cleared",state="fail"} 0' in recovered
            assert b'boutique_probe_violations_total{check="cart_cleared"} 1' in recovered
            assert b'boutique_probe_runs_total{status="ok"} 1' in recovered
            assert store.calls[0][1].encode() not in body and b"OLJCESPC7Z" not in body
        finally:
            server.shutdown()
            worker.join()


def test_opt_in_manifests_and_configmap_only_run(tmp_path, store):
    folder = ROOT / "monitoring" / "business-probe"
    deployment, service = yaml.safe_load_all((folder / "sandbox.yaml").read_text(encoding="utf8"))
    monitor, alerts = yaml.safe_load_all((folder / "monitor.yaml").read_text(encoding="utf8"))
    assert deployment["spec"]["replicas"] == 0
    pod = deployment["spec"]["template"]["spec"]
    assert not pod["automountServiceAccountToken"]
    assert service["spec"]["selector"] == deployment["spec"]["template"]["metadata"]["labels"]
    assert service["metadata"]["labels"] == monitor["spec"]["selector"]["matchLabels"]
    assert service["spec"]["ports"][0]["name"] == monitor["spec"]["endpoints"][0]["port"]
    rules = alerts["spec"]["groups"][0]["rules"]
    assert all(not rule["alert"].startswith("Boutique") for rule in rules)
    assert all(any(f'check="{check}"' in rule["expr"] for rule in rules) for check in CHECKS)
    for rule in rules:
        expr = rule["expr"]
        assert 'kube_deployment_spec_replicas{namespace="monitoring",deployment="boutique-business-probe"}' in expr
        assert 'boutique_probe_last_finished_seconds{namespace="monitoring",service="boutique-business-probe"} > 0' in expr
        assert ">= 0" in expr and "< 180" in expr
        if rule["alert"] == "SyntheticCheckoutMissing":
            assert "unless on(namespace)" in expr
        else:
            assert "and on(namespace, service, instance)" in expr
    for item in pod["volumes"][0]["configMap"]["items"]:
        target = tmp_path / item["path"]
        target.parent.mkdir()
        target.write_bytes((ROOT / item["path"]).read_bytes())
    proc = subprocess.run(
        [sys.executable, "-IB", "scripts/business_probe.py", "--base-url", store.url, "--sandbox"],
        cwd=tmp_path, capture_output=True, timeout=10, check=True,
    )
    assert json.loads(proc.stdout)["status"] == "ok"


def test_alert_chart_and_compiled_fixture_cover_every_rule_without_promtool():
    helpers = runpy.run_path(str(ROOT / "monitoring/business-probe/check_rules.py"))
    groups = helpers["rules_and_contract"]()
    checks = helpers["make_tests"](groups)["tests"]
    rule_names = {r["alert"] for g in groups for r in g["rules"]}
    scenarios = {t["name"]: t["alert_rule_test"] for t in checks}
    for name in ("not-installed", "disabled-and-residual-signals", "healthy-and-unrelated-targets"):
        assert {check["alertname"] for check in scenarios[name]} == rule_names
        assert not any(check["exp_alerts"] for check in scenarios[name])
    assert all(len(scenario) % len(rule_names) == 0 for scenario in scenarios.values())


def test_exporter_snapshots_have_exactly_one_help_and_type_per_family():
    helpers = runpy.run_path(str(ROOT / "monitoring/business-probe/check_rules.py"))
    samples = list(helpers["metric_samples"]())
    assert len(samples) == 5
    for blob, count in zip(samples, (5, 9, 9, 10, 10)):
        lines = blob.decode("ascii").splitlines()
        names = [line.split()[2] for line in lines if line.startswith("# TYPE ")]
        help_lines = [line for line in lines if line.startswith("# HELP ")]
        assert len(names) == len(set(names)) == len(help_lines) == count
        assert [line.split()[2] for line in help_lines] == names
        assert all(len(line.split()) >= 4 for line in help_lines)
        assert {line.split()[0].split("{")[0] for line in lines if not line.startswith("#")} == set(names)
