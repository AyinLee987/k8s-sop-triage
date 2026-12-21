"""One fresh sandbox observation and an in-memory review of its kubectl log snapshot."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from triage.business_probe import DEFAULT_PRODUCT, MAX_BYTES
from triage.frontend_events import BOUTIQUE_POD_FIELDS, frontend_source
from triage.holmes_io import parse_object
from triage.product_probe import _observe
from triage.product_review import review

MAX_LOG_BYTES = 4 * MAX_BYTES
_PREFIX = re.compile(rb"\[pod/([a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?)/server\] (.+)")
_METHODS = {
    "list_rpc": "frontend/RecommendationService/ListRecommendations",
    "detail_rpc": "frontend/ProductCatalogService/GetProduct",
}


def normalize(snapshot: bytes) -> bytes:
    """Bind kubectl's per-line prefix before looking for a matching request. Keep line numbers."""
    if (
        not isinstance(snapshot, bytes)
        or not 0 < len(snapshot) <= MAX_LOG_BYTES
        or not snapshot.endswith(b"\n")
    ):
        raise ValueError("incomplete log snapshot")
    out = bytearray()
    for line in snapshot[:-1].split(b"\n"):
        match = _PREFIX.fullmatch(line.removesuffix(b"\r"))
        if not match:
            raise ValueError("unbound log line")
        # v0.10.3 homeHandler writes this exact message to stdout independently
        # of logrus when ENV_PLATFORM is unset. Reserve the original line number.
        if match[2] == b"env platform is either empty or invalid":
            out.append(10)
            continue
        pod = match[1].decode("ascii")
        row = parse_object(match[2].decode("utf8"))
        if not frontend_source(row, namespace="boutique") or any(
            row.get(k, pod) != pod for k in BOUTIQUE_POD_FIELDS
        ):
            raise ValueError("conflicting source")
        row["pod"] = pod
        out.extend(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8"))
        out.append(10)
        if len(out) > MAX_LOG_BYTES:
            raise ValueError("expanded log snapshot")
    return bytes(out)


def inspect_once(
    base_url: str,
    *,
    expected_cards: int,
    read_logs: Callable[[], bytes],
    sandbox: bool = False,
    product_id: str = DEFAULT_PRODUCT,
    timeout: float = 5.0,
) -> dict:
    capture = {}
    probe = _observe(
        base_url,
        sandbox=sandbox,
        expected_cards=expected_cards,
        product_id=product_id,
        timeout=timeout,
        capture=capture,
    )
    result = {
        "probe": probe.as_dict(),
        "snapshot": "not_read",
        "stage": "unverified",
        "method": None,
        "rpc_code": None,
        "warning_line": None,
    }
    if not capture:
        return result
    try:
        raw = read_logs()
    except OSError:
        result["snapshot"] = "read_failed"
        return result
    try:
        logs = normalize(raw)
    except (ValueError, RecursionError, OverflowError):
        result["snapshot"] = "invalid"
        return result
    decision = review(
        **capture,
        logs=logs,
        http_status=probe.http_status,
        expected_cards=expected_cards,
        product_id=product_id,
    )
    result.update(
        snapshot="read",
        stage=decision.stage,
        method=_METHODS.get(decision.stage),
        warning_line=decision.warning_line,
        rpc_code=decision.rpc_code,
    )
    return result
