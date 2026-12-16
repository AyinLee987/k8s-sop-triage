"""Flag visible, unpaired cart completions behind narrow log filters. No dispatch."""

from __future__ import annotations

from triage import cart_exclusion_retry, cart_request_review, holmes_io, tool_coach

_STATUS = '"http.resp.status":500'
_DONE = "request complete"
_PATH = '"http.req.path":"/cart"'
_GET = '"http.req.method":"get"'
_ALLOWED = {_GET, _PATH, _GET + "," + _PATH, _STATUS, _DONE}


def _terms(value):
    # Only inspect a small vocabulary of fixed fields joined in sequence.
    # Never compile or search with a pattern from a tool message.
    if type(value) is not str or not value.isascii() or len(value) > 512:
        return None
    parts = value.lower().replace(r"\.", ".").split(".*")
    if len(set(parts)) != len(parts) or not set(parts) <= _ALLOWED or not {_DONE, _STATUS}.intersection(parts):
        return None
    # An escaped literal dot before '*' is not a wildcard separator.
    if value.count(".*") != len(parts) - 1 or r"\.*" in value:
        return None
    return parts


def _matches(line, parts):
    # Require literal field spelling on the actual line, even when the
    # caller used an unescaped dot. Do not claim general regex equivalence.
    text = line.lower()
    for term in parts:
        _, found, text = text.partition(term)
        if not found:
            return False
    row = holmes_io.parse_object(line)
    return (
        row.get("message") == _DONE
        and (
            _STATUS not in parts
            or (type(row.get("http.resp.status")) is int and row["http.resp.status"] == 500)
        )
        and (not any(_GET in p for p in parts) or row.get("http.req.method") == "GET")
        and (not any(_PATH in p for p in parts) or row.get("http.req.path") == "/cart")
    )


def _risk(req, reply):
    if not (source := cart_request_review._page(req, reply)):
        return None
    params, body, text, counts = source
    if params["exclude_filter"]:
        plan = cart_exclusion_retry.plan(params, body)
        if not plan or plan["action"] != "preview":
            return None
        reason = "ping"
    else:
        parts = _terms(params["filter"])
        prefix = params["pod_name"] + "/server: "
        if not parts or not all(_matches(line.removeprefix(prefix), parts) for line in text.splitlines()):
            return None
        reason = "completion"
    return {"reason": reason, "shown": counts["shown"], "available": counts["available"]}


def _advise(messages):
    if not messages or messages[-1].get("role") != "tool":
        return None
    fresh = tool_coach._arrivals(messages)
    risks = {}
    for pos, req, reply in fresh:
        try:
            risk = _risk(req, reply)
        except cart_request_review._INVALID:
            continue
        if risk:
            risks[pos["issued"]] = risk
    if not risks:
        return None
    requests = []
    pages = set()
    for gap in cart_request_review.gaps(messages) or []:
        if gap["state"] != "no_visible_error":
            continue
        refs = [r for r in gap["completions"] if r["issued"] in risks]
        if refs:
            requests.append(refs)
            pages.update(r["issued"] for r in refs)
    if not requests:
        return None
    requests.sort(key=lambda refs: (refs[0]["issued"], refs[0]["completion_line"]))
    return {
        "decision": requests[0][0]["visible_from"],
        "sources": [{"issued": k, **risks[k]} for k in sorted(pages)],
        "requests": requests,
    }


def advise(messages):
    """One private note per decision, one set of references per distinct request."""
    try:
        return _advise(messages)
    except cart_request_review._INVALID:
        return None


def describe(note):
    if not note:
        return ""
    pages = note["sources"]
    witness = note["requests"][0][0]
    parts = [
        f"第 {note['decision']} 轮的 {len(pages)} 页结果里有 {len(note['requests'])} 笔不同的 GET /cart 500，已核验页未见同一请求的错误行。",
        f"可先复查查询 #{witness['issued']} 的第 {witness['completion_line']} 行。",
    ]
    for reason, warning in (
        ("completion", "按状态字段或完成文字筛选，可能漏掉错误行。"),
        ("ping", "排除的 ping 也会匹配 shipping。核对是否只需排除探活。"),
    ):
        ids = [f"#{row['issued']}" for row in pages if row["reason"] == reason]
        if ids:
            parts.append("查询 " + "、".join(ids) + " " + warning)
    if any(r["shown"] < r["available"] for r in pages):
        parts.append("还有日志未展示。调高上限无法恢复先前被过滤的行。")
    parts.append("尽量在原始批次中按请求标识同时查错误和完成记录。重新取日志时先确认时间窗和来源。")
    return "".join(parts)
