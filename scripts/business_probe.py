"""Run one demo checkout or expose periodic independent checks for Prometheus."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from triage.business_probe import DEFAULT_PRODUCT, ProbeMetrics, run_once

EXIT = {"ok": 0, "violation": 1, "failed": 2, "unknown": 3}


def metrics_server(address: tuple[str, int], metrics: ProbeMetrics) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            pass  # Never log paths, request bodies or headers.

        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            body = self.server.snapshot
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(address, Handler)
    server.snapshot = metrics.render()
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sandbox", action="store_true", required=True,
                        help="I confirmed this is Online Boutique with mock payment and email services")
    parser.add_argument("--base-url", required=True, help="http://127.0.0.1:PORT or http://frontend.boutique.svc.cluster.local")
    parser.add_argument("--product-id", default=DEFAULT_PRODUCT)
    parser.add_argument("--quantity", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=5, help="Socket timeout per request in seconds (max 30)")
    parser.add_argument("--serve", action="store_true", help="Periodically run one check, serve /metrics")
    parser.add_argument("--interval", type=int, default=60, help="Minimum seconds between starts (default 60)")
    parser.add_argument("--listen", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9190)
    args = parser.parse_args(argv)

    def attempt():
        try:
            probe = run_once(args.base_url, sandbox=args.sandbox, product_id=args.product_id,
                             quantity=args.quantity, timeout=args.timeout)
        except ValueError as exc:
            parser.error(str(exc))
        # Keep advice legible on UTF-8 terminals and valid JSON on legacy pipes.
        ascii_only = (sys.stdout.encoding or "").lower() not in ("utf-8", "utf8")
        print(json.dumps(probe.as_dict(), sort_keys=True, ensure_ascii=ascii_only), flush=True)
        return probe

    if not args.serve:
        return EXIT[attempt().status]
    if not 1 <= args.port <= 65535 or not 15 <= args.interval <= 3600:
        parser.error("use a port in 1..65535 and interval in 15..3600")
    metrics = ProbeMetrics()
    with metrics_server((args.listen, args.port), metrics) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            while True:
                start = time.monotonic()
                metrics.record(attempt())
                server.snapshot = metrics.render()  # Scraping never creates orders.
                time.sleep(max(0, args.interval - (time.monotonic() - start)))
        except KeyboardInterrupt:
            return 0
        finally:
            server.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
