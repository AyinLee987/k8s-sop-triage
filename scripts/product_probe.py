"""Check a sandbox product page once, or serve periodic observations on /metrics."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from triage.business_probe import DEFAULT_PRODUCT, serve_metrics
from triage.product_probe import ProductMetrics, run_once, validate_settings

EXIT = {"ok": 0, "violation": 1, "failed": 2, "unknown": 3}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--sandbox", action="store_true", required=True, help="I selected a demo store")
    parser.add_argument(
        "--base-url", required=True, help="http://127.0.0.1:PORT or http://frontend.boutique.svc.cluster.local"
    )
    parser.add_argument(
        "--expected-cards", type=int, required=True, help="Expected for this catalog and product (0..4)"
    )
    parser.add_argument("--product-id", default=DEFAULT_PRODUCT)
    parser.add_argument("--timeout", type=float, default=5, help="Socket timeout in seconds (max 30)")
    parser.add_argument("--serve", action="store_true", help="Serve /metrics and run periodically")
    parser.add_argument("--interval", type=int, default=60, help="Seconds between starts (15..3600)")
    parser.add_argument("--listen", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9191)
    args = parser.parse_args(argv)
    settings = {
        "base_url": args.base_url,
        "sandbox": args.sandbox,
        "product_id": args.product_id,
        "expected_cards": args.expected_cards,
        "timeout": args.timeout,
    }
    try:
        validate_settings(**settings)
    except ValueError as exc:
        parser.error(str(exc))

    def attempt():
        result = run_once(**settings)
        print(json.dumps(result.as_dict(), sort_keys=True), flush=True)
        return result

    if not args.serve:
        return EXIT[attempt().status]
    if not 1 <= args.port <= 65535 or not 15 <= args.interval <= 3600:
        parser.error("use a port in 1..65535 and interval in 15..3600")
    return serve_metrics((args.listen, args.port), args.interval, ProductMetrics(args.expected_cards), attempt)


if __name__ == "__main__":
    raise SystemExit(main())
