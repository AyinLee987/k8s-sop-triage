"""Match a sandbox product response to its own frontend log evidence, offline only."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from triage.business_probe import DEFAULT_PRODUCT, MAX_BYTES
from triage.frontend_events import BOUTIQUE_POD_FIELDS, RPC_CODES, frontend_source
from triage.frontend_failures import _ns
from triage.holmes_io import parse_object
from triage.product_probe import (
    _expected,
    _footer_pod,
    _page_details,
    assess,
    valid_request_id,
)

_WARNING = "failed to get product recommendations"
_RPC = re.compile(
    r"(?P<detail>failed to get recommended product info \(#[A-Z0-9]{10}\): )?"
    rf"rpc error: code = (?P<code>{RPC_CODES}) desc = [^\r\n]+"
)
_ADVICE = {
    "list_rpc": "前端调用推荐列表接口时收到错误。核对该次调用和服务端日志，尚不能确定故障服务。",
    "detail_rpc": "前端已拿到推荐编号，在查询推荐商品详情时收到错误。核对目录查询，不能据此断言列表接口失败。",
    "no_warning_observed": "在这份前端日志中未看到对应警告。核对商品目录、预期和推荐对象，不据此排除下游异常。",
    "unverified": "缺少可核验的同请求证据。先核对前端日志范围、会话、请求编号和响应大小。",
    "conflict": "相同请求的警告与已展示的推荐项矛盾。核对模板版本和日志来源。",
    "unrecognized": "有同请求的推荐警告，但错误格式无法区分列表调用和详情查询。",
    "http_failure": "先检查商品页的 HTTP 请求，未测得推荐区。",
    "unusable": "当前页面无法核验，请先检查模板和模拟会话。",
}


@dataclass(frozen=True)
class ProductReview:
    """Only categorical information, counts and a local line citation may leave the validator."""

    status: str
    reason: str
    visible_cards: int | None
    stage: str
    warning_line: int | None = None
    rpc_code: str | None = None

    def as_dict(self) -> dict:
        return {**asdict(self), "advice": _ADVICE[self.stage]}


def _matched(logs, request, session, product, size, footer):
    """Use request identity, not a nearest timestamp or a shared session alone."""
    if not isinstance(logs, bytes) or len(logs) > 4 * MAX_BYTES:
        return None
    matched = []
    previous = None
    pod = None
    for line_number, line in enumerate(logs.decode("utf-8").split("\n"), 1):
        if not line.strip():
            continue
        row = parse_object(line)
        event_id = row.get("http.req.id")
        if event_id != request:
            if (
                row.get("session") == session
                and row.get("http.req.path") == "/product/" + product
                and row.get("message") == _WARNING
                and not valid_request_id(event_id)
            ):
                return None
            continue
        stamp = _ns(row.get("timestamp"))
        if (
            row.get("session") != session
            or row.get("http.req.path") != "/product/" + product
            or row.get("http.req.method") != "GET"
            or stamp is None
            or (previous is not None and stamp < previous)
            or not frontend_source(row, namespace="boutique")
        ):
            return None
        for key in BOUTIQUE_POD_FIELDS:
            if key not in row:
                continue
            current = row[key]
            if not isinstance(current, str) or not current or current.strip() != current:
                return None
            if pod is not None and pod != current:
                return None
            pod = current
        previous = stamp
        matched.append((line_number, row))
    if pod is not None and _footer_pod(footer) not in (None, pod):
        return None
    # These are the exact event shapes emitted by the pinned frontend in this
    # isolated experiment. Missing or competing events invalidate the join.
    markers = [(row.get("severity"), row.get("message")) for _, row in matched]
    opening = [("debug", "request started"), ("debug", "serving product page")]
    closing = [("debug", "request complete")]
    if markers not in (opening + closing, opening + [("warning", _WARNING)] + closing):
        return None
    end = matched[-1][1]
    if (
        matched[1][1].get("id") != product
        or type(end.get("http.resp.status")) is not int
        or end["http.resp.status"] != 200
        or type(end.get("http.resp.bytes")) is not int
        or end["http.resp.bytes"] != size
        or type(end.get("http.resp.took_ms")) is not int
        or not 0 <= end["http.resp.took_ms"] < 2**63
    ):
        return None
    # The handler measures monotonic time just outside the two log writes.
    # Allow coarse scheduling and timestamp rounding. A large discrepancy makes
    # this short local capture unsuitable for identifying a failed step.
    span = previous - _ns(matched[0][1]["timestamp"])
    if abs(span - end["http.resp.took_ms"] * 1_000_000) > 1_000_000_000:
        return None
    return matched


def review(
    *,
    http_status: int,
    body: bytes,
    logs: bytes,
    session: str,
    expected_cards: int,
    product_id: str = DEFAULT_PRODUCT,
) -> ProductReview:
    """Review a single capture, with no injection labels, RPC traces or expected fault locations."""
    _expected(expected_cards)
    if type(http_status) is not int or not 100 <= http_status <= 599:
        raise ValueError("expected an HTTP status")
    if not isinstance(session, str) or not re.fullmatch(
        r"b05e0001-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", session
    ):
        raise ValueError("expected a synthetic session")
    if not isinstance(product_id, str) or not re.fullmatch(r"[A-Z0-9]{10}", product_id):
        raise ValueError("expected a product identifier")
    if http_status != 200:
        return ProductReview("failed", "unexpected_http", None, "http_failure")
    try:
        if not isinstance(body, bytes) or len(body) > MAX_BYTES:
            raise ValueError("unusable body")
        request, cards, footer = _page_details(body.decode("utf-8"), session, product_id)
    except (ValueError, AssertionError, RecursionError):
        return ProductReview("unknown", "unrecognized_page", None, "unusable")
    status, reason = assess(cards, product_id, expected_cards)

    def result(stage, line=None, code=None):
        return ProductReview(status, reason, len(cards), stage, line, code)

    try:
        matched = _matched(logs, request, session, product_id, len(body), footer)
    except (ValueError, RecursionError, OverflowError):
        matched = None
    if not matched:
        return result("unverified")
    if len(matched) == 3:
        return result("no_warning_observed")
    line, row = matched[2]
    if cards:
        return result("conflict", line)
    error = row.get("error")
    failure = _RPC.fullmatch(error) if isinstance(error, str) else None
    if not failure:
        return result("unrecognized", line)
    return result("detail_rpc" if failure["detail"] else "list_rpc", line, failure["code"])
