"""Evaluate the checked-in alert expressions and historical controls on synthetic data only."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import yaml

from .local_loki import VERSION, QueryError, local_loki

HERE = Path(__file__).resolve().parent
PROBE = "b05e0001-1234-4000-8000-000000000001"
BUY = "/cart/checkout"
HEALTH = "/_healthz"
READY = "x-readiness-probe"
LIVE = "x-liveness-probe"


def completed(rid, code=200, ms=12, path=BUY, session="user"):
    row = {
        "message": "request complete",
        "http.req.path": path,
        "http.resp.status": code,
        "http.resp.took_ms": ms,
        "session": session,
    }
    if rid is not None:
        row["http.req.id"] = rid
    return row


def decline(rid, **updates):
    row = {
        "message": "request error",
        "http.req.path": BUY,
        "session": "user",
        "error": "charge attempt: cannot process visa_electron credit cards.",
    }
    if rid is not None:
        row["http.req.id"] = rid
    return {**row, **updates}


def errors(n, code=503, path="/"):
    return [completed(f"e-{i}", code, path=path) for i in range(n)]


def rejected(n):
    return [item for i in range(n) for item in (decline(f"d-{i}"), completed(f"d-{i}", 500))]


def examples():
    over_limit = errors(18, 200) + [completed("slow", 200, 180)]
    return {
        "healthy": [completed("shop")],
        "probe": [completed(f"p{i}", 500, 999, session=PROBE) for i in range(3)],
        "probe_session_lost": [completed(f"p{i}", 500, 999, session="") for i in range(3)],
        "probe_errors": errors(3) + [decline("probe", session=PROBE)],
        "three_5xx": errors(3),
        "two_5xx": errors(2),
        "valid_rejections": rejected(4),
        "duplicate_rejection": errors(3) + rejected(1) + [decline("d-0")],
        "orphan_rejection": errors(3) + [decline("orphan")],
        "unrelated_log": errors(3) + [{"message": "debug", "note": "cannot process some credit cards"}],
        "duplicate_complete": [completed("same", 503)] * 3,
        "wrong_status": errors(3, 502, BUY) + [decline("e-0")],
        "wrong_path": errors(3, 500, "/") + [decline("e-0")],
        "legacy": [decline(None), completed(None, 500)] * 3,
        "missing_id": [completed(None, 500)] * 3,
        "mixed": [completed(None, 500)] * 2 + errors(1) + [decline(None)],
        "checkout_422": errors(3, 422, BUY),
        "bad_duration": errors(3) + [completed("bad", 200, "bad")],
        "bad_status": errors(3) + [completed("bad", "bad")],
        "bad_json": errors(3) + ['{"message":"request complete",'],
        "exact_180": [completed("slow", 200, 180)] + [completed(str(i)) for i in range(19)],
        "median": [completed("a", 200, 199), completed("b", 200, 202)],
        "scale_500": errors(500),
        "scale_501": errors(501),
        "scale_2000": errors(2000),
        "scale_rejection": rejected(1000) + errors(3),
        "bad_missing": [{"message": "request complete"}],
        "just_over_5pct": over_limit,
        # The same 19 user requests. One fast readiness check makes the old
        # fraction exactly 5%, suppressing the strict > 5% expression.
        "health_threshold": over_limit + [completed("ready", path=HEALTH, session=READY)],
        "health_path": [completed(i, 503, 999, path=HEALTH) for i in ("a", "b", None)],
        "health_session": [
            completed("a", 500, 999, session=READY),
            completed("b", 500, 999, session=LIVE),
            completed(None, 500, 999, session=LIVE),
        ],
        "health_rejection": errors(3, 500, BUY) + [
            decline("e-0", session=READY), decline("e-1", session=LIVE),
        ],
        "health_malformed": [completed("a", ms=-1, path=HEALTH), completed("b", ms=-1, session=READY)],
        "health_lookalikes": [
            completed("a", 503, 999, "/_healthz/", READY + "-other"),
            completed("b", 503, 999, "/other/_healthz", "user-" + LIVE),
            completed("c", 503, 999, "/_healthz2", LIVE + "2"),
        ],
        "negative": [completed("bad", 200, -2)],
        "bad_mixed": [completed("slow", 200, 501), completed("bad", 200, "bad")],
        "samepath": errors(3, 500, BUY) + rejected(1) + [decline("d-0")],
        "bad_json_full": errors(3, 500, BUY)
        + [
            (
                '{"message":"request complete","http.resp.status":500,"http.req.path":"/cart/checkout",'
                '"http.resp.took_ms":800,'
            )
        ],
        "bad_range": [completed(str(j), 600, 201) for j in range(3)],
        "ambient": [
            completed("a", 500, 999, session=f"00000000-0000-4000-8000-00000000a00{i}") for i in (1, 2, 1)
        ],
        "mixed_rejections": errors(3, 505, BUY) + rejected(2) + [decline("d-1")],
        "samepath_note": errors(3, 500, BUY) + [decline("e-0", **{"http.req.path": "/"})],
        "unpaired_id": errors(3, 500, BUY) + [decline("different")],
        "too_big": [completed("g", 200, 2**63)],
        "enormous": [completed("g", 200, "9" * 400)],
        "fraction": [completed("a", 200, 200.01), completed("n", 200, 201.0)],
        "bad_noterror": [{"message": "debug", "note": "request complete"}],
        "multiple_bad": [
            completed("g", 200, "9" * 400),
            completed("n", 200, "oops"),
            completed("ok", 200, 999),
            {"message": "request complete"},
        ],
        "bad_delay_errors": [completed(f"e{i}", 500, "bad") for i in range(3)],
        "empty": [],
    }


SLOW = "BoutiqueSlowRequests"
SERVER = "BoutiqueServerErrors"
CHECKOUT = "BoutiqueCheckoutSlow"


def expressions():
    source = yaml.safe_load((HERE.parent / "loki-rules-boutique.yaml").read_text(encoding="utf8"))
    group = yaml.safe_load(source["data"]["boutique-user-side.yaml"])["groups"][0]
    rules = {rule["alert"]: rule["expr"] for rule in group["rules"]}
    return {key: rules[key] for key in (SLOW, SERVER, CHECKOUT)}


def queries(rules):
    # Keep report keys stable. The segmented and guarded series now come straight from the ConfigMap.
    old = yaml.safe_load((HERE / "baseline.yaml").read_text(encoding="utf8"))
    return {
        "errors": old[SERVER],
        "segmented": rules[SERVER],
        "keyed": (HERE / "keyed.logql").read_text(encoding="utf8"),
        "slow": old[SLOW],
        "slow_guard": rules[SLOW],
        "checkout": old[CHECKOUT],
        "checkout_guard": rules[CHECKOUT],
        "malformed": (HERE / "quality.logql").read_text(encoding="utf8"),
    }


def expected():
    """Sparse expected vectors. Omitted values must be empty, not zero or an error."""
    matrix = {
        name: {}
        for name in (
            "healthy",
            "probe",
            "ambient",
            "valid_rejections",
            "two_5xx",
            "checkout_422",
            "bad_noterror",
            "empty",
        )
    }
    for name in (
        "probe_session_lost",
        "probe_errors",
        "three_5xx",
        "missing_id",
        "bad_duration",
        "bad_json",
        "bad_delay_errors",
    ):
        matrix[name] = {"errors": 3, "segmented": 3, "keyed": 3}
    for name in (
        "duplicate_rejection",
        "orphan_rejection",
        "unrelated_log",
        "wrong_status",
        "wrong_path",
        "mixed_rejections",
        "samepath_note",
    ):
        matrix[name] = {"segmented": 3, "keyed": 3}
    for name in ("samepath", "legacy", "mixed", "unpaired_id"):
        matrix[name] = {"keyed": 3}
    matrix["duplicate_complete"] = {"errors": 3, "segmented": 3}

    for size in (500, 501, 2000):
        matrix[f"scale_{size}"] = {
            "errors": size,
            "segmented": size,
            "keyed": size if size <= 500 else "series_limit",
        }
    matrix["scale_rejection"] = {"errors": 3, "segmented": 3, "keyed": "series_limit"}

    matrix["exact_180"] = {}
    matrix["just_over_5pct"] = {"slow": 1 / 19, "slow_guard": 1 / 19}
    matrix["health_threshold"] = {"slow_guard": 1 / 19}
    matrix["health_path"] = {"errors": 3, "slow": 1}
    matrix["health_session"] = {"errors": 3, "slow": 1, "checkout": 999}
    matrix["health_rejection"] = {"segmented": 3, "keyed": 3}
    matrix["health_malformed"] = {}
    matrix["health_lookalikes"] = {"errors": 3, "segmented": 3, "keyed": 3, "slow": 1, "slow_guard": 1}
    for name, median in (("median", 200.5), ("fraction", 200.505), ("probe_session_lost", 999)):
        matrix.setdefault(name, {}).update(slow=1, slow_guard=1, checkout=median, checkout_guard=median)

    for name in ("bad_missing", "negative"):
        matrix[name] = {"malformed": 1}
    for name in ("bad_duration", "bad_delay_errors", "bad_mixed", "enormous", "multiple_bad"):
        matrix.setdefault(name, {}).update(slow="LabelFilterErr", checkout="SampleExtractionErr", malformed=1)
    matrix["bad_mixed"].update(slow_guard=1, checkout_guard=501)
    matrix["multiple_bad"].update(slow_guard=1, checkout_guard=999, malformed=3)
    matrix["bad_json"].update(slow="JSONParserErr", malformed=1)
    matrix["bad_json_full"] = {
        "errors": "JSONParserErr",
        "slow": "JSONParserErr",
        "checkout": "JSONParserErr",
        "segmented": 3,
        "keyed": 3,
        "malformed": 1,
    }
    matrix["bad_status"] = {"errors": "LabelFilterErr", "segmented": 3, "keyed": 3, "malformed": 1}
    matrix["bad_delay_errors"]["malformed"] = 3
    matrix["bad_range"] = {"slow": 1, "errors": 3, "checkout": 201, "malformed": 3}
    matrix["too_big"] = {"slow": 1, "checkout": 2**63, "malformed": 1}
    return matrix


def load(server, cases):
    # Distinct time windows keep the shipped queries intact. Always confirm ingestion,
    # including quiet cases where missing input could otherwise look like success.
    second = 10**9
    now = time.time_ns()
    start = now - now % 1_000_000 - ((len(cases) - 1) * 360 + 10) * second
    stamps = {}
    for index, (name, rows) in enumerate(cases.items()):
        stamps[name] = stamp = start + 360 * index * second
        values = [
            [str(stamp - 5 * second + i * 1_000_000), row if isinstance(row, str) else json.dumps(row)]
            for i, row in enumerate(rows)
        ]
        if values:
            server.push(values)
    count = 'sum(count_over_time({namespace="boutique", app="frontend", container="server"} [5m]))'
    for name, stamp in stamps.items():
        seen = server.query(count, stamp)
        if seen != ([len(cases[name])] if cases[name] else []):
            raise RuntimeError(f"{name}: expected {len(cases[name])} lines, got {seen}")
    return stamps


def measure(server, expression, stamp):
    try:
        values = server.query(expression, stamp)
    except QueryError as exc:
        if str(exc).startswith("400 maximum number of series (500) reached"):
            return "series_limit"
        for kind in ("LabelFilterErr", "SampleExtractionErr", "JSONParserErr"):
            if str(exc).startswith(f"400 pipeline error: '{kind}'"):
                return kind
        raise
    if len(values) > 1:
        raise ValueError("unexpected extra series")
    return values[0] if values else None


def verify(server, rules):
    checks = queries(rules)
    cases, want = examples(), expected()
    if cases.keys() != want.keys():
        raise ValueError(f"missing expectations or samples: {cases.keys() ^ want.keys()}")
    stamps = load(server, cases)
    observations = {}
    for name, stamp in stamps.items():
        result = {}
        for key, expr in checks.items():
            value = measure(server, expr, stamp)
            if value is not None:
                result[key] = value
        if result != want[name]:
            raise ValueError(f"{name}: expected {want[name]}, got {result}")
        observations[name] = result
    return {
        "loki": VERSION,
        "windows": len(cases),
        "queries": len(cases) * len(checks),
        "observations": observations,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--loki", type=Path, help="Path to the verified official Loki binary")
    mode.add_argument(
        "--print-current",
        "--print-candidates",
        action="store_true",
        help="Only print the three current expressions as JSON",
    )
    parser.add_argument("--report", type=Path, help="Write aggregate results to a new file")
    args = parser.parse_args()
    rules = expressions()
    if args.print_current:
        if args.report:
            parser.error("--report requires --loki")
        print(json.dumps(rules, indent=2))
        return
    with local_loki(args.loki) as server:
        result = verify(server, rules)
    if args.report:
        with args.report.open("x", encoding="utf8") as f:
            json.dump(result, f, indent=2)
    print(
        f"Loki {VERSION}: verified {result['windows']} windows, {result['queries']} alert and diagnostic queries"
    )


if __name__ == "__main__":
    main()
