"""Cross-check one exclusion field against previously displayed pages at handoff.

The field may rely on other evidence. An omission is a property of one display,
not a finding of missed errors. No archive, model reasoning or edits are used.
"""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    cart_request_review,
    decision_format,
    decision_status,
    dispatch_review,
    latency_filters,
    log_coverage,
    log_funnel,
    log_stages,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
    visible_claims,
    visible_failures,
    wording,
)

_LOG = "fetch_pod_logs"
_COMBINED = re.compile(
    r"(?:^|(?<=[，,；;。]))[ \t]*"
    r"(?P<both>(?P<errors>日志(?:中)?(?:无|没有)(?:错误|报错))"
    r"[ \t]*[、，,][ \t]*(?P<status>(?:无|没有)[ \t]*(?:HTTP[ \t]*)?500(?:[ \t]*(?:错误|响应|记录))?))"
    r"(?=[ \t]*(?:[，,；;。.]|$))",
    re.ASCII | re.IGNORECASE,
)


def _combined(item):
    """Locate two independent observations without offering either as a standalone edit."""
    text = item.get("why")
    if type(text) is not str or len(text) > 600 or text.count("日志") != 1:
        return None
    match = _COMBINED.search(text)
    if not match:
        return None
    scope = log_coverage._claim(item)
    # The conservative qualifier guard treats 时 followed by a space as a time
    # boundary. Preserve character offsets for an isolated numeric duration.
    context = re.sub(
        r"(^|[，,、；;。])[ \t]*耗时(?=[ \t]+[0-9]+(?:\.[0-9]+)?[ \t]*(?:ms|毫秒)[ \t]*(?:[，,、；;。.]|$))",
        lambda m: m[0][:-2] + "延迟",
        text,
    )
    if not scope or scope[0] != "frontend" or not wording._observations(context, *match.span("both")):
        return None
    return scope[1], {
        "span": list(match.span("both")),
        "clauses": {"errors": list(match.span("errors")), "http_500": list(match.span("status"))},
    }


def _partial_claim(item):
    # Preserve the old reviewer's service/replica checks. Also require the
    # narrower wording test so a condition or quotation cannot become a claim.
    scope = log_coverage._claim(item)
    if not scope:
        return None
    why = item["why"]
    matches = list(wording._LOG.finditer(why))
    if len(matches) != 1 or why.count("日志") != 1:
        return None
    start, end = matches[0].span("claim")
    if wording._observations(why, start, end):
        return (*scope, [start, end])


def _partial_page(req, reply):
    fn = req["function"]
    if (
        fn["name"] != _LOG
        or reply.get("name") != _LOG
        or reply.get("status", "success") != "success"
        or not tool_retry_context._plain(req, reply)
    ):
        return None
    params = query_review._object(fn["arguments"])
    service = log_stages._scope(params)
    if not service or len(params["pod_name"]) > 63:
        return None
    state, text = turn_replay.visible_body(params, reply, _LOG)
    if state != "verified" or not (page := log_funnel.visible_totals(params, text)):
        return None
    if page["available"] <= page["shown"]:
        return None
    return (
        service,
        params["pod_name"],
        {key: page[key] for key in ("shown", "available", "multiple_containers")},
    )


def _partials(arrivals):
    for pos, req, reply in arrivals:
        try:
            if page := _partial_page(req, reply):
                service, pod, numbers = page
                yield service, pod, {**pos, **numbers}
        except tool_coach._INVALID:
            continue


def _witnesses(arrivals):
    # Inspect the full visible prefix for conflicts, but never pair across pages.
    pages, facts, conflicts = cart_request_review._read_pages(arrivals)
    by_issue = {pos["issued"]: (req, reply) for pos, req, reply in arrivals}
    for pos, page, _ in pages:
        # Collect cross-page conflicts before checking the original filter.
        # An impossible display can veto a reused ID but never support a claim.
        source = cart_request_review._page(*by_issue[pos["issued"]])
        if not source or not latency_filters.admitted(source[0], source[2]):
            continue
        pod = source[0]["pod_name"]
        for item in visible_failures._observations(page, facts, conflicts):
            if not 500 <= item.status <= 599:
                continue
            location = {**pos, "completion_line": item.completion_line}
            if item.error_line is not None and item.error_line < item.completion_line:
                location["error_line"] = item.error_line
            yield pod, item.status, location


def _first(observations, pod, measure):
    def matches(name, status, ref):
        if pod and pod != name:
            return False
        if measure == "paired_errors":
            return "error_line" in ref
        return measure == "http_5xx" or (measure == "http_500" and status == 500)

    return min(
        ((status, ref) for name, status, ref in observations if matches(name, status, ref)),
        key=lambda x: (*_order(x[1]), x[1]["completion_line"]),
        default=None,
    )


def _note(base, detail, measure, witness):
    status, ref = witness
    return {
        **base,
        **detail,
        "kind": "visible_pair" if "error_line" in ref else "visible_status",
        "service": "frontend",
        "measure": measure,
        "status": status,
        "pages": [ref],
    }


def _combined_notes(base, pod, detail, observations, partials, hits):
    # A paired 503 contradicts the first clause only. A 500 completion
    # without the preceding error line contradicts only the second.
    error = _first(observations, pod, "paired_errors")
    status = _first(observations, pod, "http_500")
    if error and error == status:
        return [_note(base, detail, "errors_and_http_500", error)]
    notes = []
    for witness, clause, measure in ((error, "errors", "paired_errors"), (status, "http_500", "http_500")):
        if witness:
            notes.append(_note(base, {"span": detail["clauses"][clause]}, measure, witness))
    if notes:
        return notes
    pages = sorted(
        (
            p
            for s, name, p in partials
            if s == "frontend" and (not pod or pod == name) and not p["multiple_containers"]
        ),
        key=_order,
    )
    if not pages:
        return []
    by_issue = {p["issued"]: p for p in pages}
    numeric = []
    for hit in hits:
        page = by_issue.get(hit["issued"])
        if page and all(page[k] == hit[k] for k in ("turn", "visible_from", "shown", "available")):
            numeric.append({"issued": hit["issued"], "fields": hit["fields"]})
    if not numeric:
        return []
    return [
        {
            **base,
            **detail,
            "kind": "partial_display",
            "service": "frontend",
            "pages": pages,
            "numeric": numeric,
        }
    ]


def _numeric(note):
    names = {
        "timestamp": "时间戳",
        "request_id": "请求编号",
        "duration": "耗时",
        "multiple": "多处非状态字段",
    }
    pages = {p["issued"]: p for p in note["pages"]}
    parts = []
    for match in note["numeric"]:
        page = pages[match["issued"]]
        fields = "、".join(
            f"{name} {match['fields'][k]} 行" for k, name in names.items() if k in match["fields"]
        )
        parts.append(
            f"发出 #{page['issued']}，第 {page['visible_from']} 轮可见。"
            f"显示 {page['shown']}/{page['available']} 行。所示行中的数字 500 仅出现在非状态字段（{fields}）。"
        )
    other = len(pages) - len(note["numeric"])
    if other:
        parts.append(f"另有 {other} 页未显示全部，范围可能重叠。")
    return "".join(parts) + "未展示的行仍未知。请分别核实错误日志和 HTTP 500 的范围。"


def describe(note):
    """Show field-relative character positions and public source coordinates only."""
    left, right = note["span"]
    head = (
        f"第 {note['turn']} 轮提交的 {note['field']} 第 {left + 1} 至 {right} 个字符涉及 {note['service']}。"
    )
    if "clauses" in note:
        a, b = note["clauses"]["errors"]
        c, d = note["clauses"]["http_500"]
        head += f"错误日志判断在第 {a + 1} 至 {b} 个字符，HTTP 500 判断在第 {c + 1} 至 {d} 个字符。"
        if "numeric" in note:
            return head + _numeric(note)
    page = note["pages"][0]
    where = f"#{page['issued']} 从第 {page['visible_from']} 轮可见。"
    if note["kind"] in ("visible_pair", "visible_status"):
        claim = {
            "paired_errors": "错误",
            "http_500": "500",
            "http_5xx": "5xx",
            "errors_and_http_500": "错误日志和 HTTP 500",
        }[note["measure"]]
        paired = f"第 {page['error_line']} 行报错，同一请求在" if "error_line" in page else ""
        return (
            head + where + paired + f"第 {page['completion_line']} 行返回 {note.get('status', 500)}。"
            f"请核对否认{claim}的说法与时段。不能据此判定根因。"
        )
    extra = f"另有 {len(note['pages']) - 1} 页也未显示全部，可能重叠。" if len(note["pages"]) > 1 else ""
    scope = "多个容器合计" if page["multiple_containers"] else "该页"
    return (
        head
        + where
        + f"{scope}可展示 {page['available']:,} 行，显示了 {page['shown']:,} 行。"
        + extra
        + "请核对无错说法的范围。未显示的行是否出错仍未知。"
    )


def _order(row):
    return row["visible_from"], row["issued"]


def review(history, pending):
    """Called only with a verified single investigation and the current unsigned draft."""
    try:
        if not history or history[-1]["role"] != "tool" or len(pending["content"]) > 131072:
            return []
        state = decision_format.inspect(pending)
        if not state or state["final"] != "complete" or not (report := cart_claim._report(pending)):
            return []
        turn, _ = dispatch_review._inventory([*history, pending])
        arrivals = list(tool_coach._arrivals(history, latest_only=False))
        parts = observations = hits = None
        found = []
        for index, item in enumerate(report.get("not_causes", [])):
            base = {"turn": turn, "field": f"not_causes.{index}.why"}
            if combo := _combined(item):
                pod, detail = combo
                if parts is None:
                    parts = list(_partials(arrivals))
                if observations is None:
                    observations = list(_witnesses(arrivals))
                if hits is None:
                    hits = decision_status.collect(history, latest_only=False)
                found.extend(_combined_notes(base, pod, detail, observations, parts, hits))
                continue
            if claim := _partial_claim(item):
                service, pod, span = claim
                if parts is None:
                    parts = list(_partials(arrivals))
                pages = [p for s, name, p in parts if s == service and (not pod or name == pod)]
                if pages:
                    found.append(
                        {
                            **base,
                            "kind": "partial_display",
                            "service": service,
                            "span": span,
                            "pages": sorted(pages, key=_order),
                        }
                    )
            target = visible_claims.frontend_target(item["object"])
            if not target or not (denial := visible_claims.denial(item.get("why"))):
                continue
            if observations is None:
                observations = list(_witnesses(arrivals))
            pod = target["pod"].lower() if target["pod"] else None
            if witness := _first(observations, pod, denial["measure"]):
                detail = {"span": [denial["start"], denial["end"]]}
                found.append(_note(base, detail, denial["measure"], witness))
        dispatch_review._require(
            all(0 < p["turn"] < p["visible_from"] <= turn for r in found for p in r["pages"])
        )
        return found
    except dispatch_review._INVALID:
        return []
