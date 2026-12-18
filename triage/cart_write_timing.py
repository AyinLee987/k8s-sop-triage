"""Review one claimed AddItem duration using only the visible pre-answer history."""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    cart_request_review,
    cart_scope,
    claim_subject,
    dispatch_review,
    frontend_events,
    holmes_io,
    log_arguments,
    log_control,
    log_funnel,
    log_preview,
    log_stages,
    query_arguments,
    query_review,
    tool_coach,
    trajectory,
    turn_replay,
)

_CART = "cartservice"
_FRONT = "frontend"
_NAMED = re.compile(r"(?<![a-z0-9-])cartservice-[a-z0-9-]+", re.IGNORECASE | re.ASCII)
_POD = re.compile(r"(frontend|cartservice)-[a-z0-9]{8,10}-[a-z0-9]{5}")
_require = dispatch_review._require


def _claim(report):
    if not report:
        return None
    candidates = [
        (i, c) for i, c in enumerate(report["root_causes"]) if _CART in trajectory.object_services(c["object"])
    ]
    if len(candidates) != 1 or any(
        _CART in trajectory.object_services(c["object"]) for c in report.get("not_causes", ())
    ):
        return None
    i, item = candidates[0]
    names = _NAMED.findall(item["object"])
    if (
        item.get("role") != "primary"
        or trajectory.object_services(item["object"]) != [_CART]
        or len(names) > 1
        or any(not _POD.fullmatch(n) for n in names)
        or claim_subject.resolution(item["object"], set(names)) not in ("literal", "queried_pod", "qualified")
        or not (form := cart_scope.timing_claim(item.get("cause")))
    ):
        return None
    return i, form, names[0] if names else None


def _frontend(req, reply, known, facts):
    # Account for every candidate frontend page. A completion on the write
    # route, even a failed request, invalidates this narrow absence claim.
    page = cart_request_review._page(req, reply)
    _require(page)
    args, _, text, counts = page
    lines = text.splitlines()
    _require(counts["shown"] == len(lines) and not log_preview.clipped(text))
    positions = []
    local = set()
    for number, line in enumerate(lines, 1):
        if not line.lstrip().startswith("{"):
            _require("/cart" not in line and "request complete" not in line)
            continue
        row = holmes_io.parse_object(line)
        _require(frontend_events.app_source(row) and row.get("namespace", "boutique") == "boutique")
        _require(all(row.get(k, args["pod_name"]) == args["pod_name"] for k in ("hostname", "pod", "pod_name")))
        if row.get("message") != "request complete":
            continue
        method, path = row.get("http.req.method"), row.get("http.req.path")
        _require(type(path) is str and type(method) is str)
        if method.strip().upper() == "POST" and path.strip().partition("?")[0].rstrip("/") == "/cart":
            return None
        if (method, path) not in (("GET", "/cart"), ("POST", "/cart/checkout")):
            continue
        key = row.get("http.req.id")
        _require(type(key) is str and key not in local)
        local.add(key)
        _require(holmes_io._same_json(row, facts.setdefault(key, row)))
        if key not in known and row.get("http.resp.status") == 200:
            positions.append(number)
    timings = cart_scope._timings(text, known)
    _require(timings is not None and len(positions) == sum(v["n"] for v in timings.values()))
    return {
        "timings": timings,
        "lines": positions,
        "shown": counts["shown"],
        "omitted": counts["available"] - counts["shown"],
    }


def _cart(args, body):
    counts = log_funnel.visible_totals(args, body)
    _require(counts and not counts["multiple_containers"])
    text, _ = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    lines = text.splitlines()
    _require(len(lines) == counts["shown"] and not log_preview.clipped(text))
    _require(log_control._source_labels(body, "boutique", args["pod_name"]))
    positions = []
    for i, line in enumerate(lines, 1):
        if cart_scope._ADD.search(line):
            _require(cart_scope._ENTRY.fullmatch(line))
            positions.append(i)
    return positions


def _log(req, reply, pods, target):
    fn = req["function"]
    _require(query_arguments._unambiguous(req, reply))
    args = query_review._object(fn["arguments"])
    if not args:
        problem = log_arguments.diagnose(fn["arguments"])
        _require(problem and problem.service not in (_CART, _FRONT))
        return None
    pod = args["pod_name"]
    service = log_stages._scope(args)
    _require(type(pod) is str and args["namespace"] == "boutique")
    if service not in (_CART, _FRONT) and not pod.startswith((_CART, _FRONT)):
        _require(log_control._identified("boutique", pod, service))
        return None
    match = _POD.fullmatch(pod)
    _require(match and pods.setdefault(match[1], pod) == pod)
    _require(match[1] != _CART or not target or pod == target)
    _require(
        reply.get("name") == fn["name"]
        and all(m.get("images") in (None, []) and m.get("data") in (None, "") for m in (req, fn, reply))
    )
    state, body = turn_replay.visible_body(args, reply, fn["name"])
    _require(state == "verified" and len(body) <= 1_000_000)
    if not service and match[1] == _CART and args.get("end_time") == "null":
        # A literal "null" is not a usable clock. A non-page message on
        # this positive-only source cannot prove a missing write.
        _require(log_stages._scope({**args, "end_time": None}) == _CART)
        _require(
            len(body) <= 256
            and len(body.strip().splitlines()) == 1
            and "null" in body
            and "{" not in body
            and "/cart" not in body
            and "request complete" not in body
            and not cart_scope._ADD.search(body)
        )
    else:
        _require(service == match[1])
    return service, args, body


def _sources(history, target):
    turns, _ = dispatch_review._inventory(history, complete=True)
    first = next(i for i, m in enumerate(history) if m["role"] == "assistant")
    _require(
        all(m["role"] == "tool" or m["role"] == "assistant" and m.get("tool_calls") for m in history[first:])
    )
    returned = {cid: i for i, cid in enumerate((m["tool_call_id"] for m in history if m["role"] == "tool"), 1)}
    pods, known, facts = {}, {}, {}
    entries, pages, empty = [], [], []
    unsupported = 0
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        if req["function"]["name"] != "fetch_pod_logs" or not (source := _log(req, reply, pods, target)):
            continue
        service, args, body = source
        if not service:
            unsupported += 1
            continue
        ref = {**pos, "returned": returned[req["id"]]}
        if blank := log_stages.parse_page(args, body):
            _require(not blank["multiple_containers"] and reply.get("status", "no_data") == "no_data")
            if service == _FRONT:
                empty.append(ref)
            continue
        _require(reply.get("status", "success") == "success")
        if service == _FRONT:
            sample = _frontend(req, reply, known, facts)
            if sample is None:
                return None
            if sample["timings"]:
                pages.append({**ref, **sample})
        elif lines := _cart(args, body):
            entries.append({**ref, "lines": lines})
    if not entries or not pages or len(entries) + len(pages) + len(empty) > 64:
        return None
    if sum(len(p["lines"]) for p in entries + pages) > 512:
        return None
    return {
        "turn": turns + 1,
        "entries": entries,
        "pages": pages,
        "empty_frontend": empty,
        "unsupported_cart": unsupported,
    }


def review(history, pending):
    """Do not read the archive, supply an edit, infer request linkage or retry."""
    try:
        if claim := _claim(cart_claim._report(pending)):
            i, form, target = claim
            if sources := _sources(history, target):
                return {
                    "version": 1,
                    "state": "check_only",
                    "field": f"root_causes.{i}.cause",
                    "form": form,
                    **sources,
                }
    except (*dispatch_review._INVALID, StopIteration, ArithmeticError):
        pass
    return None


def describe(note):
    """Print only bounded references and aggregate observations from our own note."""
    if not note:
        return ""

    def locations(rows):
        refs = []
        for row in rows[:4]:
            text = "、".join(str(i) for i in row["lines"][:6])
            unit = "等行" if len(row["lines"]) > 6 else "行"
            refs.append(f"调用 {row['issued']}、回包 {row['returned']} 第 {text} {unit}")
        return "，".join(refs) + ("等" if len(rows) > 4 else "")

    methods = []
    for key, name in (("cart", "GET /cart"), ("checkout", "POST /cart/checkout")):
        count = sum(row["timings"].get(key, {}).get("n", 0) for row in note["pages"])
        if count:
            methods.append(f"{count} 笔 {name}")
    entries = sum(len(row["lines"]) for row in note["entries"])
    omitted = sum(row["omitted"] for row in note["pages"])
    gaps = []
    if omitted:
        gaps.append(f"计时页合计有 {omitted:,} 行未展示，页面之间可能重复。")
    if note["empty_frontend"]:
        gaps.append(f"另有 {len(note['empty_frontend'])} 次前端查询返回空结果。")
    if note["unsupported_cart"]:
        gaps.append(f"有 {note['unsupported_cart']} 次购物车查询的结束时间无效，未计入日志或空结果。")
    return (
        f"请复核 {note['field']}。{locations(note['entries'])}可见 {entries} 行加购入口，可能重复。"
        f"{locations(note['pages'])}中的成功计时按请求去重后为 {' 和 '.join(methods)}。"
        + "".join(gaps)
        + "这些记录无法确定加购慢了多久。请单独核对同一时段 POST /cart 的 302 完成记录与健康基线。"
        "HTTP 耗时还包含其他操作，要确认 AddItem 的耗时需同一次调用的起止。"
    )
