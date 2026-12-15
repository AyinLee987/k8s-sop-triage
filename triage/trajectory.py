"""Offline review of Holmes traces. No result files, prompts, cluster or credentials are read here.

Keep coordinates in the original tool_calls array, even when parallel calls complete
in another order. A decision can only use results returned *before* that decision.
The export is deliberately lossy: service names and numeric facts from a fixed
vocabulary, never arbitrary text from tools, labels, prompts or model messages.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

SERVICES = frozenset(
    [
        "frontend",
        "checkoutservice",
        "recommendationservice",
        "cartservice",
        "redis-cart",
        "productcatalogservice",
        "currencyservice",
        "adservice",
        "shippingservice",
        "paymentservice",
        "emailservice",
        "loadgenerator",
        "promo-feed-sync",
        "catalog-crawler",
        "uptime-checker",
    ]
)
SERVICE = re.compile(r"(?<![\w-])(" + "|".join(sorted(SERVICES)) + r")(?![a-z0-9_])", re.IGNORECASE | re.ASCII)
TOOLS = {
    "fetch_pod_logs",
    "fetch_skill",
    "kubernetes_tabular_query",
    "kubernetes_jq_query",
    "kubernetes_count",
    "boutique_pod_metrics",
    "TodoWrite",
}
MECHANISMS = {"app", "cpu", "network", "config", "unknown"}


def services(text):
    return list(dict.fromkeys(m.group(1).lower() for m in SERVICE.finditer(str(text))))


def _dict(x):
    return x if isinstance(x, dict) else {}


def _list(x):
    return x if isinstance(x, list) else []


def _id(x):
    return x if isinstance(x, str) and x.strip() else None


def _integer(x, minimum=0, maximum=10**9):
    if re.fullmatch(r"-?[0-9]{1,12}", str(x)) and minimum <= int(x) <= maximum:
        return int(x)
    return None


def _enum(x, allowed):
    return x if isinstance(x, str) and x in allowed else "unknown"


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError("ambiguous report")
    return obj


def parse_report(record):
    """Read just the final report, never silently fall back to an earlier draft."""
    text = record.get("result", record.get("analysis"))
    if ("result" in record or "analysis" in record) and (not isinstance(text, str) or not text.strip()):
        return None
    if isinstance(text, str) and text.strip():
        parts = re.split(r"(?im)^[ \t]*\x60{3}json\b[ \t]*", text)
        if len(parts) > 1:
            block, end, _ = parts[-1].partition(chr(96) * 3)
            if not end:
                return None
        else:
            block = text
        try:
            obj = json.loads(block.strip(), object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            return None
    else:
        obj = record.get("answer")
    if not isinstance(obj, dict) or not isinstance(obj.get("root_causes"), list):
        return None
    for field in ("root_causes", "not_causes"):
        values = obj.get(field, [])
        if not isinstance(values, list) or any(
            not isinstance(v, dict) or not isinstance(v.get("object"), str) for v in values
        ):
            return None
    if not isinstance(obj.get("unexplained", []), list):
        return None
    return obj


def _metrics(content, pod_ids):
    """Read only the agent-visible, per-pod window numerator and denominator."""
    rows = []
    header = False
    for line in content.splitlines():
        if not line.startswith("|"):
            continue
        cells = [v.strip() for v in line.strip().strip("|").split("|")]
        if len(cells) < 5:
            continue
        if cells[0] == "Pod":
            header = cells[4] == "被限流周期占比(窗口)"
            continue
        svc = services(cells[0])
        match = re.fullmatch(r"\d+(?:\.\d+)?%\s*[（(](\d{1,12})/(\d{1,12})[）)]", cells[4])
        if header and len(svc) == 1 and match and re.fullmatch(r"[a-z0-9.-]{1,253}", cells[0]):
            hit, total = map(int, match.groups())
            if 0 <= hit <= total and total:
                ns = "boutique" if "命名空间 boutique 各 Pod 的资源指标" in content else None
                target = pod_ids.setdefault((ns, cells[0]), len(pod_ids) + 1)
                rows.append({"service": svc[0], "target": target, "throttled_periods": hit, "periods": total})
    return rows


def _arguments(call):
    raw = _dict(call.get("function")).get("arguments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            return None
    return raw if isinstance(raw, dict) else None


def _retry_controls(events, log_args):
    """Compare raw parameters locally. Never export the parameter values, signatures or clock times."""
    successes = defaultdict(list)
    for call in sorted(log_args, key=lambda c: (events[c - 1]["turn"], c)):
        ev = events[call - 1]
        if ev["status"] == "success" and ev.get("target") and ev["boutique"]:
            signature = json.dumps(log_args[call], sort_keys=True)
            successes[signature].append(ev)
    for call, args in log_args.items():
        event = events[call - 1]
        fields = event.get("literal_null", [])
        if len(fields) != 1 or event["status"] not in ("no_data", "error"):
            continue
        # Require the *only* change to be a string literal replaced by JSON null.
        # This includes namespace, pod, filters, start, end, limit and any extension fields.
        signature = json.dumps({**args, fields[0]: None}, sort_keys=True)
        for control in successes.get(signature, []):
            if control["turn"] < event["visible_from"]:
                continue
            event["retry_call"] = control["call"]
            event["retry_visible_from"] = control["visible_from"]
            event["fixed_range"] = all(
                re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", str(args.get(key)))
                for key in ("start_time", "end_time")
            )
            break


def _log_body(content):
    """A successful call containing only the tool's parameter echo is not a usable control."""
    body = content.split("The tool call output follows on the next line.")[-1]
    body = re.sub(r"(?m)^Params used for the tool call:.*$", "", body).strip()
    if body.startswith("tool_call_metadata="):
        try:
            _, end = json.JSONDecoder().raw_decode(body, len("tool_call_metadata="))
        except (ValueError, RecursionError):
            return ""
        body = body[end:].strip()
    return body


def _features(event, params, content, pod_ids):
    if event["tool"] == "boutique_pod_metrics":
        event["window_s"] = _integer(params.get("window_seconds"), 1, 86400)
        if event["status"] == "success":
            event["pod_cpu"] = _metrics(content, pod_ids)
    if event["tool"] == "fetch_pod_logs":
        body = _log_body(content)
        names = services(params.get("pod_name", ""))
        event["service"] = names[0] if len(names) == 1 else None
        event["boutique"] = params.get("namespace") == "boutique"
        # Holmes can apply the string "null" as a literal include/exclude pattern,
        # or reject it as a timestamp. It is never synonymous with JSON null.
        event["open_end"] = params.get("end_time") in (None, "")
        event["start_s"] = _integer(params.get("start_time"), -86400, 0)
        event["filtered"] = any(params.get(k) not in (None, "") for k in ("filter", "exclude_filter"))
        fields = [k for k in ("filter", "exclude_filter", "start_time", "end_time") if params.get(k) == "null"]
        if fields:
            event["literal_null"] = fields
        if "filter" in fields and event["status"] == "no_data":
            # Numeric evidence from the visible tool summary. The argument echo alone is not evidence.
            match = re.search(
                r"(?m)^Total logs found before filtering: ([0-9,]{1,13})\r?\n(?:\r?\n)?"
                r"Filtering Applied:\r?\n +1\. Include filter: 'null'\r?\n +→ Matched: 0 logs\b",
                body,
            )
            if match and (count := _integer(match[1].replace(",", ""), 1)):
                event["before_zero_match"] = count
        if event["status"] == "success":
            if not body:
                event["missing_log_body"] = True
            event["signals"] = [
                name
                for name, pattern in (
                    ("collector_busy", r"collector busy"),
                    ("payment_refusal", r"cannot process visa_electron|unacceptedcreditcard"),
                    ("connection_refused", r"connection refused"),
                    ("deadline", r"deadline exceeded|i/o timeout"),
                    ("empty_cart", r"EmptyCartAsync called"),
                    ("checkout_paid", r"payment went through"),
                )
                if re.search(pattern, body, re.IGNORECASE)
            ]


def normalize(record, pod_ids=None):
    """Join assistant requests, actually visible responses and tool metadata by original ID."""
    messages = _list(record.get("messages") or record.get("conversation_history"))
    calls = [_dict(c) for c in _list(record.get("tool_calls"))]
    requests, responses = defaultdict(list), defaultdict(list)
    turn = 0
    invalid = not messages or _dict(messages[-1]).get("role") != "assistant"
    if pod_ids is None:
        pod_ids = {}
    last = _dict(messages[-1]) if messages else {}
    report = record.get("result", record.get("analysis"))
    if (
        not isinstance(report, str)
        or not report.strip()
        or str(last.get("content") or "").strip() != report.strip()
    ):
        invalid = True
    if last.get("tool_calls"):
        invalid = True
    for pos, message in enumerate(messages):
        msg = _dict(message)
        if msg.get("role") == "assistant":
            turn += 1
            for req in _list(msg.get("tool_calls")):
                cid = _id(_dict(req).get("id"))
                invalid |= not cid
                requests[cid].append((turn, pos, _dict(req)))
        if msg.get("role") == "tool":
            cid = _id(msg.get("tool_call_id"))
            invalid |= not cid
            responses[cid].append((turn, pos, msg))
    counts = Counter(_id(c.get("tool_call_id")) for c in calls)
    invalid |= not calls or set(counts) != set(requests) or set(counts) != set(responses)
    events = []
    log_args = {}
    for index, call in enumerate(calls, 1):
        cid = _id(call.get("tool_call_id"))
        result = _dict(call.get("result"))
        tool = _enum(call.get("tool_name"), TOOLS)
        event = {
            "call": index,
            "turn": None,
            "visible_from": None,
            "tool": tool,
            "status": _enum(result.get("status"), {"success", "error", "no_data"}),
        }
        events.append(event)
        if not cid or counts[cid] != 1 or len(requests[cid]) != 1 or len(responses[cid]) != 1:
            invalid = True
            continue
        sent, before, request = requests[cid][0]
        returned, after, msg = responses[cid][0]
        if (
            before >= after
            or _dict(request.get("function")).get("name") != call.get("tool_name")
            or (msg.get("name") and msg["name"] != call.get("tool_name"))
            or not isinstance(msg.get("content"), str)
        ):
            invalid = True
            continue
        event.update(turn=sent, visible_from=returned + 1)
        params = _arguments(request)
        _features(event, params or {}, msg["content"], pod_ids)
        if (
            event["status"] == "unknown"
            or returned >= turn
            or event.get("missing_log_body")
            or (event["status"] == "success" and not msg["content"].strip())
        ):
            invalid = True
        if event["tool"] == "fetch_pod_logs":
            if params is None:
                event["invalid_arguments"] = True
                continue
            log_args[index] = params
            pod = _id(params.get("pod_name"))
            if pod:
                key = (_id(params.get("namespace")), pod)
                event["target"] = pod_ids.setdefault(key, len(pod_ids) + 1)
    if not invalid:
        _retry_controls(events, log_args)
    return turn, events, not invalid


def object_services(text):
    """Ignore aliases inside parenthetical image/config notes on a named object."""
    text = str(text)
    primary = services(re.sub(r"[(（][^()（）]*[）)]", " ", text))
    return primary or services(text)


# v0.10.3 PlaceOrder preparation, before payment. Only an explicit unresolved
# pre-payment interval activates this path. The edges are candidates, not runtime proof.
PRE_PAYMENT = ("cartservice", "productcatalogservice", "currencyservice", "shippingservice")


def _gaps(report):
    residuals = (report or {}).get("unexplained", [])
    paths = []
    for item in residuals:
        text = str(item)
        if (
            "checkoutservice" in services(text)
            and re.search(r"PlaceOrder\]?\s*(?:→|->|至|到)\s*\[?payment\b", text, re.IGNORECASE)
            and not re.search(r"payment.{0,12}(?:后|after)|支付后|扣款后", text, re.IGNORECASE)
            and re.search(r"耗时|等待|延迟|[0-9]\s*ms", text)
        ):
            paths.append({"stage": "checkout_before_payment", "possible_dependencies": list(PRE_PAYMENT)})
            break
    return paths


def _scoped(logs, pod_ids, obj, svc):
    targets = [
        pod_ids.get(("boutique", name))
        for name in re.findall(rf"(?<![a-z0-9-]){re.escape(svc)}-[a-z0-9-]+", obj)
    ]
    return [
        event for event in logs[svc] if event["boutique"] and (not targets or event.get("target") in targets)
    ]


def _covered(event, scope):
    """Only suppress a duplicate investigation prompt, never infer identical wall-clock intervals."""
    return any(
        other["status"] == "success"
        and other.get("target") == event.get("target")
        and not other["filtered"]
        and other["open_end"]
        and event["open_end"]
        and event["start_s"] is not None
        and other["start_s"] is not None
        and other["start_s"] <= event["start_s"]
        for other in scope
    )


def _has_sidecar_attribution(reason):
    # Treat uncertain and negated assertions as check-only. The affirmative
    # vocabulary is intentionally small. A busy collector alone proves nothing.
    if re.search(
        r"未|无证|不|难以|可能|尚|待核|无法|没有|缺乏|非|否认|排除|假设|如果|若|存疑|疑似|推测|或许|假如|并无|并没|[?？]",
        reason.replace("跟不上", "积压"),
    ):
        return False
    return bool(
        re.search(
            r"(?:log-shipper|sidecar|边车).{0,90}(?:被限流|限流导致).{0,150}(?:拖慢|阻塞|导致)",
            reason,
            re.IGNORECASE,
        )
    )


def _claim(section, index, value):
    return {
        "id": f"{section}.{index}",
        "services": object_services(value.get("object", "")),
        "mechanism": _enum(value.get("mechanism"), MECHANISMS),
        "role": _enum(value.get("role"), {"primary", "secondary"}),
        "confidence": _enum(value.get("confidence"), {"high", "medium", "low"}),
    }


def review(record):
    """Screen unsupported inferences. Never assign benchmark labels or modify the raw record."""
    if not isinstance(record, dict):
        raise TypeError("expected a Holmes JSON object")
    if record.get("record_only"):
        return {"version": 1, "state": "record_only", "events": [], "claims": [], "findings": []}
    pod_ids = {}
    turns, events, linked = normalize(record, pod_ids)
    report = parse_report(record)
    findings, claims = [], []
    gaps = _gaps(report)

    def flag(code, claim=None, refs=(), action="check", service=None):
        refs = sorted({e["call"] for e in refs})
        findings.append({"code": code, "claim": claim, "calls": refs, "action": action, "service": service})

    if not linked:
        flag("incomplete_trace", action="abstain")
    if report is None:
        flag("malformed_report", action="abstain")
    if record.get("error"):
        flag("run_error", action="abstain")
    # A later successful query of the same pod is only a follow-up. Different
    # filters or windows may not recover the missing information.
    visible = [e for e in events if e["visible_from"] and e["visible_from"] <= turns]
    logs = defaultdict(list)
    for e in visible:
        if e.get("service"):
            logs[e["service"]].append(e)
    for queries in logs.values():
        for e in queries:
            if e["status"] in ("error", "no_data"):
                e["follow_up"] = next(
                    (
                        q["call"]
                        for q in sorted(queries, key=lambda q: q["turn"])
                        if q.get("target") == e.get("target")
                        and q["turn"] >= e["visible_from"]
                        and q["status"] == "success"
                    ),
                    None,
                )
    for section in ("root_causes", "not_causes"):
        for index, value in enumerate((report or {}).get(section, [])):
            claim = _claim(section, index, value)
            claims.append(claim)
            cid = claim["id"]
            reason = str(value.get("cause" if section == "root_causes" else "why") or "")
            alternatives = str(value.get("alternatives", []))
            if not claim["services"]:
                continue
            service = claim["services"][0]
            queries = _scoped(logs, pod_ids, value["object"], service)
            claim["tags"] = [
                name
                for name, pattern in (
                    ("aggregate_acknowledged", r"聚合|Pod 级|Pod级"),
                    ("not_distinguishable", r"不确定|无法区分|无法确定|缺少|分不清"),
                    ("transport_alternative", r"network|网络"),
                    ("client_time", r"往返|客户端|调用方|RTT"),
                    ("container_attribution", r"log-shipper|sidecar|边车"),
                    ("refusal", r"visa_electron|拒收|卡种"),
                    ("temporary", r"短暂|瞬间|一过性"),
                    ("zero_drops", r"0 ?丢包|丢包为? ?0|无丢包"),
                )
                if re.search(pattern, reason + " " + alternatives, re.IGNORECASE)
            ]
            if section == "not_causes":
                for svc in claim["services"]:
                    scoped = _scoped(logs, pod_ids, value["object"], svc)
                    q = [e for e in scoped if e["status"] in ("no_data", "error") and not _covered(e, scoped)]
                    if (
                        report.get("unexplained")
                        and q
                        and re.search(r"日志|logs?", reason, re.IGNORECASE)
                        and re.search(
                            r"无错误|无异常|无报错|没有错误|正常|Ready|Running", reason, re.IGNORECASE
                        )
                    ):
                        # Empty logs alone do not justify changing a diagnosis.
                        measurements = re.search(r"\d\s*(ms|毫秒)|span|链路追踪|调用级", reason, re.IGNORECASE)
                        attempts = [
                            e for e in q
                            if e["status"] == "no_data" and not e["filtered"] and e["open_end"] and e["start_s"]
                        ]
                        relevant = any(svc in g["possible_dependencies"] for g in gaps)
                        scope_ok = len({e.get("target") for e in scoped}) == 1 and len(q) == len(scoped)
                        unsupported = (
                            relevant
                            and not measurements
                            and scope_ok
                            and len({e["turn"] for e in attempts}) >= 2
                            and re.search(r"日志.{0,20}(?:无|没有|0 条)", reason)
                        )
                        action = "reopen" if unsupported else "check"
                        flag("empty_logs_exclusion", cid, attempts if unsupported else q, action, svc)
                continue
            cpu = [
                e
                for e in visible
                if any(s["service"] == service and s["throttled_periods"] for s in e.get("pod_cpu", []))
            ]
            if (
                claim["mechanism"] == "cpu"
                and cpu
                and re.search(r"sidecar|边车|log-shipper", reason, re.IGNORECASE)
            ):
                relevant = [e for e in queries if "collector_busy" in e.get("signals", [])]
                # A mention, a negation or a reported alternative is not a positive attribution.
                attribution = _has_sidecar_attribution(reason)
                if attribution:
                    claim["tags"].append("explicit_sidecar_cause")
                targets = {m["target"] for e in cpu for m in e["pod_cpu"] if m["service"] == service}
                spans = [e["window_s"] for e in cpu if e.get("window_s")]
                aligned = [
                    e
                    for e in relevant
                    if e.get("target") in targets
                    and e["open_end"]
                    and e["start_s"]
                    and spans
                    and -e["start_s"] >= max(spans)
                ]
                safe = (
                    attribution
                    and len(claim["services"]) == 1
                    and len(targets) == 1
                    and aligned
                    and all(e["window_s"] for e in cpu)
                    and {"aggregate_acknowledged", "not_distinguishable"} <= set(claim["tags"])
                )
                flag("pod_container_scope", cid, cpu + aligned, "qualify" if safe else "check", service)
            if re.search(r"visa_electron|拒收.{0,4}卡|卡种校验|unacceptedcreditcard", reason, re.IGNORECASE):
                flag(
                    "refusal_baseline",
                    cid,
                    [e for e in queries if "payment_refusal" in e.get("signals", [])],
                    service=service,
                )
            if re.search(r"滚动更新|重建|发布|重启", reason) and re.search(
                r"短暂|瞬间|同一毫秒|一过性|约 ?[0-9]+ ?[s秒] ?内", reason
            ):
                flag(
                    "transient_scope",
                    cid,
                    [e for e in visible if "connection_refused" in e.get("signals", [])],
                    service=service,
                )
            if (
                claim["mechanism"] == "app"
                and re.search(r"网络|network", alternatives, re.IGNORECASE)
                and re.search(r"延迟|变慢|耗时|停顿|超时|[0-9]\s*ms", reason, re.IGNORECASE)
            ):
                flag(
                    "latency_boundary",
                    cid,
                    [e for e in queries if e["status"] == "success"],
                    "check",
                    service,
                )
            if claim["confidence"] == "high" and re.search(
                r"哪一端|哪一侧|哪一头|分不清|无法区分|无法确定", alternatives
            ):
                flag("confidence_conflict", cid, queries, service=service)
    # Tool-use checks are independent of report claims and never authorize an edit.
    for e in sorted(visible, key=lambda v: (v["turn"], v["call"])):
        if e.get("invalid_arguments"):
            flag("invalid_log_arguments", refs=[e])
        elif e.get("literal_null") and e["status"] in ("no_data", "error"):
            if e.get("retry_call"):
                flag("log_parameter_retry", refs=[e, events[e["retry_call"] - 1]], service=e["service"])
            else:
                flag("literal_log_parameter", refs=[e], service=e["service"])
    state = (
        "abstain" if any(f["action"] == "abstain" for f in findings) else "review" if findings else "no_flags"
    )
    return {
        "version": 1,
        "state": state,
        "turns": turns,
        "events": events,
        "claims": claims,
        "gaps": gaps,
        "unexplained_count": len((report or {}).get("unexplained", [])),
        "findings": findings,
    }
