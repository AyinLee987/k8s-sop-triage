"""Check whether a claimed application stall also cites a gRPC probe dial deadline.

An event's last observation is not the start of a probe. Matching the object
name and configured port does not authenticate a Pod UID or link any business
RPC. No query execution, resource identifiers or report text in the result.
"""

from __future__ import annotations

import re
from ipaddress import IPv4Address

from triage import (
    cart_claim,
    claim_subject,
    currency_timing,
    dispatch_review,
    log_funnel,
    log_preview,
    log_stages,
    query_review,
    series_window,
    tool_coach,
    trajectory,
    turn_replay,
)
from triage.log_time import NS, timestamp_ns

_SERVICE = "currencyservice"
_POD = re.compile(r"(?<![a-z0-9-])currencyservice-[a-z0-9]{8,10}-[a-z0-9]{5}(?![a-z0-9-])")
_ANY_POD = re.compile(r"(?<![a-z0-9-])currencyservice-[a-z0-9-]+", re.ASCII | re.IGNORECASE)
_EVENT = "kubernetes_tabular_query"
_LOG = "fetch_pod_logs"
_FIELDS = (".lastTimestamp", ".type", ".reason", ".involvedObject.name", ".message", ".count")
_ROW = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\s+Warning\s+Unhealthy\s+(\S+)\s+"
    r"(Readiness|Liveness) probe failed: timeout: failed to connect service "
    r'"([0-9.]{7,15}):7000" within 1s: context deadline exceeded\s+([1-9]\d{0,8})',
    re.ASCII,
)
_CITE = re.compile(r'failed to connect service ("?)([0-9.]{7,15}):7000\1 within 1s(?![0-9a-z])')
_INVALID = (*dispatch_review._INVALID, ArithmeticError)


_KIND = re.compile(
    r"(?<![a-z])(readiness|liveness|startup)(?![a-z])|就绪|存活|活性|启动探针", re.IGNORECASE | re.ASCII
)
_NAMED = {
    "readiness": "readiness",
    "liveness": "liveness",
    "就绪": "readiness",
    "存活": "liveness",
    "活性": "liveness",
}
_CLOCK = r"((?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9])"
_LATEST = re.compile(
    r"\s*失败\s*[×xX]\s*([1-9][0-9]{0,8})\s*(?:（\s*至\s*" + _CLOCK + r"\s*）|\(\s*至\s*" + _CLOCK + r"\s*\))"
)
_OTHER_POD = re.compile(r"[a-z0-9-]+-[a-z0-9]{8,10}-[a-z0-9]{5}", re.ASCII | re.IGNORECASE)


def _references(line, pod):
    """Supported citations give a kind alone or a count with a printed last clock.

    Reject unbound times, counts or object references instead of silently
    discarding qualifiers and matching only the address.
    """
    if (
        set(trajectory.services(line)) - {_SERVICE}
        or set(_OTHER_POD.findall(line)) - {pod}
        or "/" in re.sub(r"(?<![a-zA-Z0-9-])boutique/pod/" + re.escape(pod), "", line)
        or re.search(
            r"(?<![a-z])(?:uid|namespace|ns)(?![a-z])|[a-z0-9-]+\s*命名空间|命名空间\s*(?:为|是|[:：=])?\s*[a-z0-9-]+",
            line,
            re.IGNORECASE | re.ASCII,
        )
    ):
        return None
    refs = {}
    rest = []
    offset = 0
    for match in _KIND.finditer(line):
        kind = _NAMED.get(match[0].lower())
        if not kind or kind in refs:
            return None
        rest.append(line[offset : match.start()])
        offset = match.end()
        last = _LATEST.match(line, offset)
        if last:
            refs[kind] = (int(last[1]), last[2] or last[3])
            offset = last.end()
        else:
            refs[kind] = None
    rest.append(line[offset:])
    # A partial group, additional clock, unparsed time zone or count cannot
    # certify a specific observation.
    residue = _CITE.sub("", " ".join(rest)).replace(pod, "")
    if (
        re.search(r"\d|[×]|[a-z]+\s+probe failed|时区|UTC|GMT|计数|次数", residue, re.IGNORECASE)
        or len({v is None for v in refs.values()}) > 1
    ):
        return None
    return refs


def _select(events, refs):
    """Keep the same table row for kind, count and last observed second."""
    if not refs:
        return events
    selected = []
    for event in events:
        _, stamp, kind, _, _, count = event
        if kind not in refs:
            continue
        if refs[kind]:
            # Compare printed clocks only. A second day with this same
            # clock and count makes a bare time ambiguous.
            seconds = stamp // NS % 86400
            clock = f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
            if refs[kind] != (count, clock):
                continue
        selected.append(event)
    for kind, last in refs.items():
        times = {e[1] for e in selected if e[2] == kind}
        if not times or (last and len(times) != 1):
            return []
    if any(refs.values()) and len({e[1] // (86400 * NS) for e in selected}) != 1:
        return []
    return selected


def _target(report):
    choices = [
        (i, c)
        for i, c in enumerate(report.get("root_causes", ()))
        if _SERVICE in trajectory.object_services(c["object"])
    ]
    if len(choices) != 1 or any(
        _SERVICE in trajectory.object_services(x["object"]) for x in report.get("not_causes", ())
    ):
        return None
    i, c = choices[0]
    names = _POD.findall(c["object"])
    if (
        len(names) != 1
        or _ANY_POD.findall(c["object"]) != names
        or claim_subject.resolution(c["object"], set(names)) != "queried_pod"
        or c.get("mechanism") != "app"
        or c.get("role") != "primary"
    ):
        return None
    evidence = c.get("evidence")
    if not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence):
        return None
    hits = [
        j
        for j, line in enumerate(evidence)
        if len(line) <= 1024
        and "failed to connect service" in line
        and re.search(r":7000(?!\d)", line)
        and re.search(r"超时|timeout|deadline exceeded", line, re.IGNORECASE)
        and not re.search(r"假设|并未|没有发生|误判|并非|不存在|撤回|未见|否认|无此|错误引用|没有出现", line)
    ]
    if len(hits) != 1:
        return None
    line = evidence[hits[0]]
    addresses = _CITE.findall(line)
    if (
        len(addresses) != 1
        or line.count("failed to connect service") != 1
        or set(_ANY_POD.findall(line)) - {names[0]}
    ):
        return None
    host = IPv4Address(addresses[0][1])
    if set(re.findall(r"(?<![0-9.])(?:[0-9]+[.]){3}[0-9]+:[0-9]+", line)) != {str(host) + ":7000"}:
        return None
    refs = _references(line, names[0])
    if refs is None:
        return None
    return names[0], i, hits[0], host, refs


def _table(args, body, pod):
    if args.get("namespace") != "boutique" or args.get("kind") != "events" or len(body) > 1_000_000:
        return []
    if args.get("field_selector") is not None or args.get("label_selector") is not None:
        return []
    data = query_review._object(body)
    if query_review._classify("table", args, data) != "nonempty":
        return []
    columns = tuple(c.partition(":")[2] for c in args["columns"].split(","))
    if columns != _FIELDS:
        return []
    found = []
    for n, line in enumerate(data["rows"], 1):
        if not line.isprintable() or len(line) > 2048 or not (match := _ROW.fullmatch(line.strip())):
            continue
        at, subject, kind, ip, count = match.groups()
        if subject != pod or (stamp := timestamp_ns(at)) is None:
            continue
        host = IPv4Address(ip)
        if host.is_unspecified or host.is_multicast or host.is_loopback:
            continue
        found.append((stamp, kind.lower(), host, n, int(count)))
    return found


def _window(args, body):
    counts = log_funnel.visible_totals(args, body)
    if not counts or counts["multiple_containers"] or len(body) > 1_000_000:
        return None
    text, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    bounds = series_window._window(args, footer)
    if not bounds:
        return None
    # A verified window can contain warnings, startup messages or an
    # unsupported schema. Only homogeneous business pages supply event times.
    try:
        rows = currency_timing._read(text, args, footer, _SERVICE)
    except _INVALID:
        rows = []
    span = None
    if rows and len(rows) == counts["shown"] and bounds[0] <= rows[0].time <= rows[-1].time < bounds[1]:
        span = (rows[0].time, rows[-1].time)
    return bounds, span


def _coverage(stamp, windows):
    # The supported projection prints seconds. Require that the full
    # printed second fits the interval before considering it contained.
    end = stamp + NS
    if not windows:
        return "no_window"
    if any(span and span[0] <= stamp and end <= span[1] for _, _, span in windows):
        return "page_span"
    if any(span and span[0] < end and stamp <= span[1] for _, _, span in windows):
        return "partial_span"
    if any(a <= stamp and end <= b for _, (a, b), _ in windows):
        return "query_only"
    if any(a < end and stamp < b for _, (a, b), _ in windows):
        return "partial_query"
    return "outside"


def _inspect(history, pod, host, refs):
    turns, _ = dispatch_review._inventory(history, complete=True)
    first = next(i for i, m in enumerate(history) if m["role"] == "assistant")
    if any(
        m["role"] != "tool" and (m["role"] != "assistant" or not m.get("tool_calls")) for m in history[first:]
    ):
        return None
    returned = {cid: i for i, cid in enumerate((m["tool_call_id"] for m in history if m["role"] == "tool"), 1)}
    events = []
    windows = []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        name = fn["name"]
        if name not in (_EVENT, _LOG):
            continue
        args = query_review._object(fn["arguments"])
        state, body = turn_replay.visible_body(args, reply, name)
        if state != "verified":
            continue
        ref = {**pos, "returned": returned[req["id"]]}
        if name == _EVENT:
            events.extend((ref, *row) for row in _table(args, body, pod))
        elif (
            log_stages._scope(args) == _SERVICE and args["pod_name"] == pod and (window := _window(args, body))
        ):
            windows.append((ref, *window))
    if not events or len(events) > 64 or len(windows) > 64 or {e[3] for e in events} != {host}:
        return None
    events = _select(events, refs)
    if not events:
        return None
    unique = {}
    for ref, stamp, kind, _, row, _ in events:
        unique.setdefault(
            (stamp, kind),
            {
                **ref,
                "row": row,
                "probe": kind,
                "coverage": _coverage(stamp, windows),
            },
        )
    return {
        "turn": turns + 1,
        "event_rows": len(events),
        "matched_by": "count_clock" if any(refs.values()) else "kind" if refs else "address",
        "observations": list(unique.values()),
        "windows": [{**ref, "business": bool(span)} for ref, _, span in windows],
    }


def review(history, pending):
    """Ask to reconcile the cited probe deadline with the application mechanism."""
    try:
        if not (report := cart_claim._report(pending)) or not (target := _target(report)):
            return None
        pod, index, line, host, refs = target
        if not (source := _inspect(history, pod, host, refs)):
            return None
        return {
            "version": 2,
            "state": "check_only",
            "phase": "dial",
            "field": f"root_causes.{index}.mechanism",
            "basis": f"root_causes.{index}.evidence.{line}",
            **source,
        }
    except (*_INVALID, StopIteration):
        return None


def describe(note):
    if not note:
        return ""
    observations = note["observations"]
    windows = note["windows"]
    labels = {"readiness": "就绪", "liveness": "存活"}
    locations = "，".join(
        f"{labels[r['probe']]}探针见调用 {r['issued']}、回包 {r['returned']} 第 {r['row']} 行"
        for r in observations[:4]
    )
    if len(observations) > 4:
        locations += "等"
    evidence = "没有可核实的同名日志查询窗口。"
    if windows:
        business = sum(w["business"] for w in windows)
        counts = [
            (sum(r["coverage"] in states for r in observations), message)
            for states, message in [
                ({"page_span", "partial_span"}, "与页内业务记录首末时段相交"),
                ({"query_only"}, "只落在查询窗口内"),
                ({"partial_query"}, "仅部分落入查询窗口"),
                ({"outside"}, "在全部查询窗口之外"),
            ]
        ]
        summary = "，".join(f"{n} 个事件整秒{message}" for n, message in counts if n)
        evidence = f"可核实 {len(windows)} 个查询窗口，其中 {business} 页有可核时的换汇业务记录。{summary}。"
    qualifier = {
        "count_clock": "探针类型、累计数与最近发生时分秒均相符。原文未指明日期和时区，按表中打印值核对。",
        "kind": "只按引用的探针类型筛选，缺少具体发生时刻。",
        "address": "引用没有指定探针类型和时刻，证据为同目标的候选行。",
    }[note["matched_by"]]
    return (
        f"请对照 {note['basis']} 复核 {note['field']}。{locations}。目标名、地址和端口与引用相符。"
        f"{qualifier}若探针实现与 Kubernetes v1.33 一致，探针在等待建立连接时超时，gRPC 尚未就绪，也未发出健康检查 RPC。底层连接可能已接通。"
        + evidence
        + "表中缺少对象 UID，时钟未校准。事件行数不能代表独立故障次数，不能据此确认丢包或某次业务调用的等待位置。"
        "请分别核对连接阶段的证据和进程内处理时间，保留其他解释。"
    )
