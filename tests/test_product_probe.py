"""Exercise a single GET, metric snapshots, and the real sandbox file layout on loopback."""

import json
import re
import subprocess
import sys
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
import yaml
from test_product_page import page

from scripts.product_probe import main
from triage.business_probe import DEFAULT_PRODUCT, MAX_BYTES, metrics_server
from triage.product_probe import ProductMetrics, run_once

ROOT = Path(__file__).resolve().parents[1]
IDS = ("66VCHSJNUP", "1YMWWN1N4O", "L9ECAV7KIM", "2ZYFJ3GM2N")


@pytest.fixture
def store():
    class Site(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            site = self.server
            cookies = SimpleCookie(self.headers["Cookie"])
            session = cookies["shop_session-id"].value
            site.calls.append((self.command, self.path, session, cookies["shop_currency"].value))
            if site.status is None:
                self.close_connection = True
                return
            self.send_response(site.status)
            body = site.transform(page(session, site.ids).encode("utf8"))
            if site.status == 302:
                self.send_header("Location", "/cart")
            self.send_header("Content-Type", site.mime)
            for name, value in site.extra:
                self.send_header(name, value)
            if site.chunked:
                self.send_header("Transfer-Encoding", "chunked")
                body = f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
            else:
                self.send_header("Content-Length", str(len(body) + site.extra_bytes))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionError, OSError):
                pass  # Client rejected the status, headers or length before reading.

    with HTTPServer(("127.0.0.1", 0), Site) as site:
        site.calls = []
        site.status, site.ids = 200, IDS
        site.mime, site.extra = "text/html; charset=utf-8", []
        site.chunked, site.extra_bytes = False, 0
        site.transform = lambda body: body
        site.url = f"http://127.0.0.1:{site.server_port}"
        worker = Thread(target=site.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield site
        finally:
            site.shutdown()
            worker.join(timeout=2)


def check(site, expected=4):
    return run_once(site.url, sandbox=True, expected_cards=expected)


def test_synthetic_session_one_get_and_no_identifiers_in_output(store, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    for chunked in (False, True):
        store.chunked = chunked
        result = check(store)
        assert (result.status, result.reason, result.http_status, result.visible_cards) == ("ok", "", 200, 4)
        assert 0 <= result.duration_seconds < 10
    assert len(store.calls) == 2
    assert store.calls[0][2] != store.calls[1][2]
    for method, path, session, currency in store.calls:
        assert (method, path, currency) == ("GET", "/product/" + DEFAULT_PRODUCT, "USD")
        assert re.fullmatch("b05e0001-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", session)
        assert all(token not in json.dumps(result.as_dict()) for token in (session, DEFAULT_PRODUCT, *IDS))


@pytest.mark.parametrize(
    ("ids", "expected", "status", "reason"),
    [
        ((), 0, "ok", ""),
        (IDS[:1], 1, "ok", ""),
        ((), 4, "violation", "count_mismatch"),
        (IDS, 1, "violation", "count_mismatch"),
        (IDS + ("0PUK6V6EV0",), 4, "violation", "count_mismatch"),
        (IDS[:3] + (IDS[0],), 4, "violation", "duplicate_product"),
        (IDS[:3] + (DEFAULT_PRODUCT,), 4, "violation", "current_product"),
    ],
)
def test_observation(store, ids, expected, status, reason):
    store.ids = ids
    result = check(store, expected)
    assert (result.status, result.reason, result.visible_cards) == (status, reason, len(ids))
    assert len(store.calls) == 1


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("extra_bytes", 1),
        ("mime", "application/json"),
        ("mime", "text/html; charset=gbk"),
        ("extra", [("Content-Type", "text/html")]),
        ("extra", [("Content-Encoding", "gzip")]),
        ("extra", [("Content-Length", "60")]),
        ("extra", [("Transfer-Encoding", "other")]),
        ("transform", lambda b: b[:-30]),
        ("transform", lambda b: b + b" " * MAX_BYTES),
        ("transform", lambda b: b + b"\xff"),
        ("transform", lambda b: b.replace(b"b05e0001", b"b05e0002")),
        ("transform", lambda b: b.replace(b"You May Also Like", b"Something else")),
    ],
)
def test_unusable_response_does_not_report_an_empty_section(store, key, value):
    setattr(store, key, value)
    result = check(store)
    assert (result.status, result.visible_cards, result.http_status) == ("unknown", None, 200)
    assert len(store.calls) == 1


@pytest.mark.parametrize("code", [None, 204, 302, 401, 404, 500, 503])
def test_no_redirect_or_retry(store, code):
    store.status = code
    result = check(store)
    assert (result.status, result.http_status, result.visible_cards) == ("failed", code, None)
    assert result.reason == ("transport" if code is None else "unexpected_http")
    assert len(store.calls) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"sandbox": False},
        {"sandbox": 1},
        {"base_url": "http://localhost:8080"},
        {"base_url": "http://user@127.0.0.1:8080"},
        {"base_url": "http://frontend.boutique.svc.cluster.local:8080"},
        {"product_id": DEFAULT_PRODUCT + "?currency=EUR"},
        {"product_id": "a" * 10},
        {"product_id": None},
        {"expected_cards": True},
        {"expected_cards": 1.0},
        {"expected_cards": -1},
        {"expected_cards": 5},
        {"timeout": True},
        {"timeout": float("nan")},
        {"timeout": 31},
        {"timeout": 0},
    ],
)
def test_invalid_settings_never_connect(store, changes, monkeypatch):
    monkeypatch.setattr(
        "triage.product_probe.http.client.HTTPConnection", lambda *_a, **_k: pytest.fail("connect")
    )
    config = {"sandbox": True, "base_url": store.url, "expected_cards": 4}
    with pytest.raises(ValueError):
        run_once(**{**config, **changes})


def test_metrics_have_no_stale_count_and_scrapes_never_make_requests(store, monkeypatch):
    metrics = ProductMetrics(4)
    cold = metrics.render()
    assert (
        b"last_finished_seconds 0\n" in cold
        and b"last_status" not in cold
        and b"last_visible_cards" not in cold
    )
    with metrics_server(("127.0.0.1", 0), metrics) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            for ids, code, mime, status, count in (
                (IDS, 200, "text/html", "ok", 4),
                ((), 200, "text/html", "violation", 0),
                ((), 200, "text/plain", "unknown", None),
                ((), 500, "text/html", "failed", None),
            ):
                store.ids, store.status, store.mime = ids, code, mime
                metrics.record(check(store))
                server.snapshot = metrics.render()
                for _ in range(2):
                    client = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    client.request("GET", "/metrics")
                    payload = client.getresponse().read().decode("ascii")
                    client.close()
                    assert payload.encode() == server.snapshot
                    assert len(re.findall(r'_last_status\{status="[^"]+"\} 1\n', payload)) == 1
                    assert f'_last_status{{status="{status}"}} 1\n' in payload
                    assert f'_runs_total{{status="{status}"}} 1\n' in payload
                    assert "_expected_cards 4\n" in payload
                    if count is None:
                        assert "last_visible_cards" not in payload
                    else:
                        assert f"_last_visible_cards {count}\n" in payload
                    assert all(token not in payload for token in ("http", "b05e0001", DEFAULT_PRODUCT, *IDS))
        finally:
            server.shutdown()
            worker.join(timeout=2)
    assert len(store.calls) == 4
    with pytest.raises(ValueError):
        metrics.record(check(store, expected=0))


def test_cli_in_isolated_three_file_configmap(tmp_path, store):
    sandbox = ROOT / "monitoring/product-probe/sandbox.yaml"
    deployment = next(yaml.safe_load_all(sandbox.read_text(encoding="utf8")))
    items = deployment["spec"]["template"]["spec"]["volumes"][0]["configMap"]["items"]
    for item in items:
        target = tmp_path / item["path"]
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((ROOT / item["path"]).read_bytes())
    for http, mime, expected, status, code in (
        (200, "text/html", 4, "ok", 0),
        (200, "text/html", 3, "violation", 1),
        (302, "text/html", 4, "failed", 2),
        (200, "text/plain", 4, "unknown", 3),
    ):
        store.status, store.mime = http, mime
        args = ["--sandbox", "--base-url", store.url, "--expected-cards", str(expected)]
        proc = subprocess.run(
            [sys.executable, "-IB", "scripts/product_probe.py", *args],
            cwd=tmp_path,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode == code and not proc.stderr, proc.stderr
        assert json.loads(proc.stdout)["status"] == status
        assert b"b05e0001" not in proc.stdout
    assert len(store.calls) == 4


@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--sandbox"],
        ["--sand", "--expected-cards", "4"],
        ["--expected-cards", "4"],
        ["--sandbox", "--expected-cards", "5"],
        ["--sandbox", "--expected-cards", "0", "--port", "0"],
        ["--sandbox", "--expected-cards", "4", "--interval", "14"],
    ],
)
def test_bad_cli_never_starts_a_server(store, flags, monkeypatch):
    monkeypatch.setattr("scripts.product_probe.serve_metrics", lambda *_a: pytest.fail("bind"))
    with pytest.raises(SystemExit) as exc:
        main(["--base-url", store.url, "--serve", *flags])
    assert exc.value.code == 2 and not store.calls


@pytest.mark.parametrize("length", ["60", "42, 60", "60, 60", "1,"])
@pytest.mark.parametrize("code", [200, 302, 503])
def test_ambiguous_length_preserves_status_without_accepting_a_body_or_retrying(store, code, length):
    store.status = code
    store.extra = [("Content-Length", length)]
    result = check(store)
    assert len(store.calls) == 1 and result.http_status == code and result.visible_cards is None
    if code == 200:
        assert (result.status, result.reason) == ("unknown", "unrecognized_page")
    else:
        assert (result.status, result.reason) == ("failed", "unexpected_http")
    metrics = ProductMetrics(4)
    metrics.record(result)
    rendered = metrics.render().decode()
    assert f'_last_status{{status="{result.status}"}} 1\n' in rendered
    assert "last_visible_cards" not in rendered


@pytest.mark.parametrize("code", [200, 503])
def test_parser_rejection_after_reading_headers_preserves_only_status(store, monkeypatch, code):
    import http.client
    from email.message import Message

    def reject(response):
        response.status = code
        response.headers = Message()
        response.headers["Content-Length"] = "42"
        response.headers["Content-Length"] = "60"
        raise http.client.HTTPException("synthetic library message")

    monkeypatch.setattr(http.client.HTTPResponse, "begin", reject)
    answer = check(store)
    assert answer.http_status == code
    assert answer.status == ("unknown" if code == 200 else "failed")
    assert answer.visible_cards is None and "synthetic" not in repr(answer)
