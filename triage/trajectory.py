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

from triage import confidence, log_control, log_stages, tool_evidence
from triage.boutique import MECHANISMS, SERVICES
from triage.frontend_failures import evidence as frontend_evidence
from triage.holmes_io import (
    diagnosis_block,
    envelope_problem,
    evidence_history,
    outcome_problem,
    replay_counts_match,
    terminal_problem,
)
from triage.log_preview import FOOTER, clipped, log_signals, split_output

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


_RUN_FAILURES = (
    "reported_error", "holmes_error", "incomplete_answer", "invalid_history", "answer_mismatch", "invalid_output"
)


def _final_report(record):
    if "result" in record or "analysis" in record:
        text = record.get("result", record.get("analysis"))
        if issue := terminal_problem(record, text, chat="result" not in record):
            return None, issue
        obj, status = diagnosis_block(text)
        if obj is None:
            return None, status
    else:
        if issue := envelope_problem(record):
            return None, issue
        if "messages" in record or "conversation_history" in record:
            return None, "invalid_history"
        obj = record.get("answer")
        if isinstance(obj, dict) and (issue := outcome_problem(obj)):
            return None, issue
    if not isinstance(obj, dict) or not isinstance(obj.get("root_causes"), list):
        return None, "malformed"
    for field in ("root_causes", "not_causes"):
        values = obj.get(field, [])
        if not isinstance(values, list) or any(
            not isinstance(v, dict) or not isinstance(v.get("object"), str) for v in values
        ):
            return None, "malformed"
    if not isinstance(obj.get("unexplained", []), list):
        return None, "malformed"
    return obj, "complete"


def parse_report(record):
    """Read just the final report, never silently fall back to an earlier draft."""
    return _final_report(record)[0]


def _metrics(content, pod_ids):
    """Read one contiguous Pod table. Never inherit its header or namespace across another table."""
    text = _log_body(content)
    if re.findall(r"(?m)^命名空间 (\S+) 各 Pod 的资源指标\s*$", text) != ["boutique"]:
        return []
    table = text.split("命名空间 boutique 各 Pod 的资源指标", 1)[1].strip().splitlines()
    if len(table) < 3 or not table[0].startswith("|"):
        return []
    header = [v.strip() for v in table[0].strip("|").split("|")]
    if (
        len(header) != 10 or header[:2] != ["Pod", "已运行"]
        or header[4:6] != ["被限流周期占比(窗口)", "被限流周期占比(启动以来)"]
        or not re.fullmatch(r"(?:\|---){10}\|", table[1])
    ):
        return []
    rows = []
    for line in table[2:]:
        if not line.startswith("|"):
            break
        cells = [v.strip() for v in line.strip().strip("|").split("|")]
        if len(cells) != len(header) or not re.fullmatch(r"[a-z0-9.-]{1,253}", cells[0]):
            return []
        svc = services(cells[0])
        if len(svc) != 1:
            continue
        match = re.fullmatch(r"(\d{1,3})%\s*[（(](\d{1,12})/(\d{1,12})[）)]", cells[4])
        if not match:
            if cells[4] != "-":
                return []
            # A missing replica reading is not evidence for a single Pod.
            hit = total = None
        else:
            percent, hit, total = map(int, match.groups())
            if not total or hit > total or percent != round(100 * hit / total):
                return []
        age = re.fullmatch(r"(\d{1,7}) 分钟|(\d{1,5}\.\d) 小时", cells[1])
        age_s = None
        if age:
            age_s = int(age[1]) * 60 if age[1] else round(float(age[2]) * 3600)
        target = pod_ids.setdefault(("boutique", cells[0]), len(pod_ids) + 1)
        rows.append({"service": svc[0], "target": target, "age_s_approx": age_s,
                     "throttled_periods": hit, "periods": total})
    return rows


def _arguments(call):
    raw = _dict(call.get("function")).get("arguments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            return None
    return raw if isinstance(raw, dict) else None


def _query_order(event):
    """Prefer the first dispatched follow-up, then the earliest visible reply within its batch."""
    return event["turn"], event["visible_from"], event["call"]


def _retry_controls(events, log_args, blocked):
    """Compare raw parameters locally. Never export the parameter values, signatures or clock times."""
    successes = defaultdict(list)
    for call in sorted(log_args, key=lambda c: _query_order(events[c - 1])):
        ev = events[call - 1]
        if call not in blocked and ev["status"] == "success" and ev.get("target") and ev["boutique"]:
            signature = json.dumps(log_args[call], sort_keys=True)
            successes[signature].append(ev)
    for call, args in log_args.items():
        event = events[call - 1]
        fields = event.get("literal_null", [])
        if call in blocked or len(fields) != 1 or event["status"] not in ("no_data", "error"):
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


def _busy_sidecar(params, lines, footer):
    """A substring in a mixed Pod log, query footer or a negative status is insufficient."""
    selectors = [params[k] for k in ("container_name", "container") if params.get(k) not in ("", None)]
    if not selectors or any(name != "log-shipper" for name in selectors):
        return False
    if any(params.get(k) for k in ("previous", "previous_logs", "all_containers")):
        return False
    if FOOTER.search(lines) or "LOG QUERY METADATA" in lines:
        return False
    if footer:
        labels = {
            "Pod": params.get("pod_name"),
            "Namespace": params.get("namespace"),
            "Container": "log-shipper",
            "Container Name": "log-shipper",
        }
        for key in ("Pod", "Namespace"):
            if footer.splitlines().count(f"- {key}: {labels[key]}") != 1:
                return False
        allowed = {f"- {key}: {value}" for key, value in labels.items()}
        if any(
            line not in allowed
            and re.match(r"^\s*[-*]?\s*(?:pods?|namespaces?|containers?|log\s*source)\b", line, re.IGNORECASE)
            for line in footer.splitlines()
        ):
            return False
    seen = False
    for line in lines.splitlines():
        if "collector busy" not in line.lower():
            continue
        msg = line.strip()
        if msg.startswith("{"):
            try:
                item = _dict(json.loads(msg, object_pairs_hook=_unique_fields))
            except (ValueError, RecursionError):
                return False
            if any(item.get(k, "log-shipper") != "log-shipper" for k in ("container_name", "container")):
                return False
            for key in ("namespace", "pod", "pod_name"):
                if key in item and item[key] != params.get("namespace" if key == "namespace" else "pod_name"):
                    return False
            if "message" in item and "msg" in item and item["message"] != item["msg"]:
                return False
            msg = item.get("message", item.get("msg"))
        if not isinstance(msg, str) or msg.strip().lower() != "collector busy":
            return False
        seen = True
    return seen


def _metric_times(body):
    """Historical nominal window and current scrape wait. Neither supplies sample timestamps."""
    if "采集等待" in body or "限流周期采样端点" in body:
        if body.count("采集等待") != 1 or "窗口 = 最近约" in body:
            return None, None
        wait = re.search(r"(?m)^采集等待合计约 ([0-9]{1,5}) 秒。各指标独立刷新，", body)
        return None, _integer(wait[1], 1, 86400) if wait else None
    spans = re.findall(r"(?m)^(?:说明：)?窗口 = 最近约 ([0-9]{1,5}) 秒[；。]", body)
    return (_integer(spans[0], 1, 86400) if len(spans) == 1 else None), None


def _features(event, params, content, pod_ids, metric_waits=None):
    if event["tool"] == "boutique_pod_metrics":
        event["requested_window_s"] = _integer(params.get("window_seconds"), 1, 86400)
        if event["status"] == "success":
            event["window_s"], wait = _metric_times(_log_body(content))
            if wait is not None and metric_waits is not None:
                metric_waits[event["call"]] = wait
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
        if "filter" in fields and event["status"] == "no_data" and not clipped(body):
            # Numeric evidence from the visible tool summary. The argument echo alone is not evidence.
            match = re.search(
                r"(?m)^Total logs found before filtering: ([0-9,]{1,13})\r?\n(?:\r?\n)?"
                r"Filtering Applied:\r?\n +1\. Include filter: 'null'\r?\n +→ Matched: 0 logs\b",
                body,
            )
            if match and (count := _integer(match[1].replace(",", ""), 1)):
                event["before_zero_match"] = count
        if event["status"] == "success":
            lines, footer = split_output(body)
            if not lines.strip():
                event["missing_log_body"] = True
            event["signals"] = log_signals(lines)
            if "collector_busy" in event["signals"]:
                event["sidecar_log"] = _busy_sidecar(params, lines, footer)


def normalize(record, pod_ids=None):
    """Join assistant requests, actually visible responses and tool metadata by original ID."""
    return _normalize(record, pod_ids, {}, {})


def observation_events(record, *, log_args=None, conflicts=None, metric_waits=None):
    """Keep linked observations even with a malformed diagnosis, never with a failed run."""
    if not isinstance(record, dict) or record.get("record_only") or _final_report(record)[1] in _RUN_FAILURES:
        return None
    _, events, linked = _normalize(
        record, None, log_args if log_args is not None else {}, {}, conflicts=conflicts, metric_waits=metric_waits
    )
    return events if linked else None


def _normalize(record, pod_ids, log_args, coverage, *, conflicts=None, blocked=None, metric_waits=None):
    """Keep query parameters local to the caller, never in the exported event list."""
    if blocked is None:
        blocked = set()
    messages = evidence_history(record) or []
    if not messages and "messages" in record and "conversation_history" in record:
        return 0, [], False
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
    if "analysis" in record and "result" not in record and not replay_counts_match(record, turn):
        invalid = True
    counts = Counter(_id(c.get("tool_call_id")) for c in calls)
    invalid |= not calls or set(counts) != set(requests) or set(counts) != set(responses)
    events = []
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
        _features(event, params or {}, msg["content"], pod_ids, metric_waits)
        if (tool == "fetch_pod_logs" or (conflicts is not None and tool == "boutique_pod_metrics")) and (
            event["status"] in ("success", "no_data")
        ):
            body = _log_body(msg["content"])
            problem = tool_evidence.problem(call, params, msg, body, compare_archive=True)
            if not problem and params is not None and _reopen_request(event, params):
                problem = log_stages.reopen_problem(params, body)
            elif not problem and params is not None and tool == "fetch_pod_logs" and (
                event["status"] == "no_data" and "LOG QUERY METADATA" in body
            ):
                selection = {k: params.get(k) for k in log_stages._FIELDS}
                if not log_stages.parse_page(selection, body):
                    problem = "empty_page"
            if problem or params is None:
                if conflicts is not None:
                    conflicts[index] = problem or "arguments"
                blocked.add(index)
                event.pop("before_zero_match", None)
            elif tool == "fetch_pod_logs" and event["status"] == "success" and not log_control.usable(params, body):
                blocked.add(index)
        elif tool == "fetch_pod_logs" and event["status"] == "error" and log_control.conflicting_error(
            call, params, msg
        ):
            blocked.add(index)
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
            if event["status"] == "success":
                coverage[index] = _display_coverage(msg["content"], result.get("data"), params, visible=body)
            pod = _id(params.get("pod_name"))
            if pod:
                key = (_id(params.get("namespace")), pod)
                event["target"] = pod_ids.setdefault(key, len(pod_ids) + 1)
    if not invalid:
        _retry_controls(events, log_args, blocked)
    return turn, events, not invalid


def object_services(text):
    """Ignore aliases inside parenthetical image/config notes on a named object."""
    text = str(text)
    primary = services(re.sub(r"[(（][^()（）]*[）)]", " ", text))
    return primary or services(text)


# v0.10.3 PlaceOrder preparation, before payment. Only an explicit unresolved
# pre-payment interval activates this path. The edges are candidates, not runtime proof.
PRE_PAYMENT = ("cartservice", "productcatalogservice", "currencyservice", "shippingservice")
_PAYMENT_EDGE = r"(?:PlaceOrder|\[PlaceOrder\])\s*(?:→|->|至|到)\s*(?:payment\b|\[payment\])"


def _gaps(report):
    """Surface a timed interval for investigation, including ranges and annotated endpoints."""
    for item in (report or {}).get("unexplained", []):
        if not isinstance(item, str) or "checkoutservice" not in services(item):
            continue
        edge = re.search(_PAYMENT_EDGE, item, re.IGNORECASE | re.ASCII)
        if not edge:
            continue
        clause = re.split(r"[，,;；。！？?\n]", item[edge.end():].lstrip(" ，,"), 1)[0]
        if re.search(r"后|\bafter\b", clause, re.IGNORECASE):
            continue
        durations = re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*(?:m?s\b|毫?秒)", clause, re.IGNORECASE | re.ASCII)
        if any(re.search("[1-9]", value) for value in durations):
            return [{"stage": "checkout_before_payment", "possible_dependencies": list(PRE_PAYMENT)}]
    return []


def _direct_wait(item):
    """Only an explicit, standalone unresolved wait may support an edit."""
    if not isinstance(item, str):
        return False
    match = re.fullmatch(
        rf"checkoutservice\s*[:：]?\s*{_PAYMENT_EDGE}\s*[,，:]?\s*(?:耗时|等待|延迟)\s*(?:约\s*)?"
        r"([0-9]{1,9}(?:\.[0-9]{1,6})?)\s*(?:ms|毫秒)[。.]?",
        item.strip(), re.IGNORECASE | re.ASCII,
    )
    return bool(match and float(match[1]) > 0)


def _scoped(logs, pod_ids, obj, svc):
    targets = [
        pod_ids.get(("boutique", name))
        for name in re.findall(rf"(?<![a-z0-9-]){re.escape(svc)}-[a-z0-9-]+", obj)
    ]
    return [
        event for event in logs[svc] if event["boutique"] and (not targets or event.get("target") in targets)
    ]


def _log_source(params):
    """Compare containers, previous/current and extension options without exporting them."""
    selection = {"start_time", "end_time", "filter", "exclude_filter", "limit"}
    return json.dumps({k: v for k, v in params.items() if k not in selection}, sort_keys=True)


def _display_coverage(content, payload, params, *, visible=None):
    """True only for an exact, unfiltered tool result. None means no display metadata."""
    if clipped(payload) or clipped(visible if visible is not None else _log_body(content)):
        return False
    if "LOG QUERY METADATA" not in content and not (
        isinstance(payload, str) and "LOG QUERY METADATA" in payload
    ):
        return None
    if not isinstance(payload, str) or not payload or not content.endswith(payload):
        return False
    body, footer = split_output(payload)
    if (
        not footer or not body.strip() or "Filtering Applied:" in footer
        or "- Container(s): Multiple containers" in footer
    ):
        return False
    count = len(body.split("\n"))
    limit = params.get("limit")
    if limit is not None and (_integer(limit, 1) or 0) < count:
        return False
    total = [v for v in footer.splitlines() if v.startswith("Total logs found before filtering:")]
    display = [v for v in footer.splitlines() if v.startswith("Display:")]
    return (
        total == [f"Total logs found before filtering: {count:,}"]
        and display == [f"Display: Showing all {count:,} logs"]
    )


def _covered(event, scope, sources, log_args, coverage, blocked):
    """Suppress a duplicate prompt only. Even a full page cannot prove clock alignment."""
    return event["call"] not in blocked and any(
        other["status"] == "success"
        and other["call"] not in blocked
        and event.get("target")
        and other["turn"] >= event["visible_from"]
        and sources[other["call"]] == sources[event["call"]]
        and (
            coverage[other["call"]] is True
            or (
                coverage[other["call"]] is None
                and log_args[other["call"]].get("limit") == log_args[event["call"]].get("limit")
            )
        )
        and not other["filtered"]
        and other["open_end"]
        and event["open_end"]
        and event["start_s"] is not None
        and other["start_s"] is not None
        and other["start_s"] <= event["start_s"]
        for other in scope
    )


def _has_sidecar_attribution(reason):
    # Bind the subject and predicate in a single affirmative assertion. Do not search across
    # a quotation, qualifier, negation or second subject, even when it includes the same words.
    return bool(
        re.fullmatch(
            r"(?:log-shipper|sidecar|边车)(?:容器)?\s*被\s*(?:CPU\s*)?限流\s*[,，]?\s*(?:从而|进而)?"
            r"(?:(?:拖慢|阻塞)(?:应用|业务|用户|服务|下单|请求){1,3}"
            r"|导致(?:应用|业务|用户|服务|下单|请求){1,3}(?:延迟|变慢|阻塞|超时|响应变慢))[。.]?",
            reason.strip(),
            re.IGNORECASE,
        )
    )


def _container_uncertainty(alternatives):
    """Require the unresolved distinction to be *which container*, not an unrelated missing baseline."""
    items = [alternatives] if isinstance(alternatives, str) else _list(alternatives)
    if len(items) != 1 or not isinstance(items[0], str):
        return False
    return bool(re.fullmatch(
        r"Pod\s*(?:级(?:聚合|汇总)?|聚合|汇总)(?:指标|数据|读数|值)?\s*[,，]?\s*"
        r"(?:无法区分|无法确定|分不清)(?:(?:具体|哪个|哪一|哪一个)容器|主容器和边车)(?:被限流)?[。.]?",
        items[0].strip(), re.IGNORECASE,
    ))


def _standalone(value, fields):
    """The candidate replaces a whole item. Preserve any extra evidence or qualifications."""
    return all(k in fields or v in (None, "", [], {}) for k, v in value.items())


def _log_only_exclusion(value, claimed_services):
    """An editable exclusion must rest solely on clean logs and optionally Pod readiness."""
    if not _standalone(value, {"object", "why"}) or not isinstance(value.get("why"), str):
        return False
    # Rebuilding a grouped exclusion from service names would lose Pod or other qualifiers.
    names = re.split(r"\s*[,，、]\s*", value["object"].strip().lower())
    if names != claimed_services:
        return False
    logs = r"日志(?:中)?\s*(?:无|没有)(?:错误|异常|报错)"
    ready = r"Pod\s*(?:正常|Ready|Running)"
    return bool(re.fullmatch(
        rf"(?:{logs}(?:\s*[,，]\s*{ready})?|{ready}\s*[,，]\s*{logs})[。.]?",
        value["why"].strip(), re.IGNORECASE,
    ))


def _current_app(params):
    """Only the main container or default selection is eligible for a service-level edit."""
    return (
        params.keys() <= log_control.LOG_FIELDS
        and all(params.get(k) in (None, "", "server") for k in ("container", "container_name"))
        and not any(params.get(k) for k in ("previous", "previous_logs", "all_containers"))
        and (params.get("limit") is None or _integer(params["limit"], 1) is not None)
    )


def _reopen_request(event, params):
    """Candidate request only. The corresponding visible reply must pass separately."""
    return (
        event["tool"] == "fetch_pod_logs"
        and event["status"] == "no_data"
        and event["boutique"]
        and not event["filtered"]
        and event["open_end"]
        and bool(event["start_s"])
        and _current_app(params)
        and all(
            params.get(k) is None or params[k] is False for k in ("previous", "previous_logs", "all_containers")
        )
    )


def _sidecar_scope(metrics, queries, pod_ids, obj, service):
    """Restrict edits to one stable Pod, with an immediate follow-up to the latest visible sample."""
    named = re.fullmatch(
        rf"(?:boutique/)?(?:(?:pod|deployment|service)/)?({re.escape(service)}(?:-[a-z0-9.-]+)?)",
        obj.strip(), re.IGNORECASE,
    )
    if not named:
        return []
    target = None
    last_age = last_return = 0
    snapshots = sorted(metrics, key=lambda event: event["visible_from"])
    for event in snapshots:
        rows = [row for row in event.get("pod_cpu", []) if row["service"] == service]
        if len(rows) != 1 or not rows[0]["throttled_periods"] or not event.get("window_s"):
            return []
        row = rows[0]
        age = row["age_s_approx"]
        if (
            not age or age < last_age or age - 30 <= event["window_s"]
            or target not in (None, row["target"]) or event["turn"] < last_return
        ):
            return []
        target, last_age, last_return = row["target"], age, event["visible_from"]
    if named[1].lower() != service and pod_ids.get(("boutique", named[1].lower())) != target:
        return []
    latest = snapshots[-1]
    return [
        event for event in queries
        if event.get("sidecar_log") and event.get("target") == target and not event["filtered"]
        and event["open_end"] and event["start_s"] and -event["start_s"] >= latest["window_s"]
        and event["turn"] == latest["visible_from"]
    ]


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
    log_args = {}
    coverage = {}
    conflicts = {}
    # Keep blocked calls in the timeline and the exclusion scope. Removing
    # them can turn two empty pages plus a conflict into a permitted rewrite.
    blocked = set()
    turns, events, linked = _normalize(record, pod_ids, log_args, coverage, conflicts=conflicts, blocked=blocked)
    sources = {call: _log_source(args) for call, args in log_args.items()}
    sources_known = None
    report, issue = _final_report(record)
    findings, claims = [], []
    gaps = _gaps(report)
    # Keep review findings even if an independent explanation, proposed action
    # or other material could depend on the original claim. Never rewrite it.
    standalone = _standalone(report or {}, {"root_causes", "not_causes", "unexplained"})

    def flag(code, claim=None, refs=(), action="check", service=None):
        refs = sorted({e["call"] for e in refs})
        if action in ("qualify", "reopen") and any(call in conflicts for call in refs):
            action = "check"
        findings.append({"code": code, "claim": claim, "calls": refs, "action": action, "service": service})

    if not linked:
        flag("incomplete_trace", action="abstain")
    if report is None:
        if issue == "nonfinal":
            flag("nonfinal_report", action="abstain")
        elif issue in _RUN_FAILURES:
            flag("run_error", action="abstain")
        else:
            flag("malformed_report", action="abstain")
    # A later successful query of the same pod is only a follow-up. Different
    # filters or windows may not recover the missing information.
    visible = [e for e in events if e["visible_from"] and e["visible_from"] <= turns]
    failures = None

    def related(kind, text):
        # A generic connection-refused line elsewhere in a log page cannot establish
        # a rollout or account for a reported burst. Cite only the observed symptom.
        from triage import latency_filters
        from triage.frontend_failures import mentions_failure

        nonlocal failures
        if failures is None:
            failures = frontend_evidence(record, visible) if linked else []
        matches = [e for e in failures if mentions_failure(kind, text, e)]
        # The report alone warrants a check. Cite a call only if the symptom
        # is unique before filtering and that page obeys its own query.
        if len(matches) != 1:
            return []
        call = matches[0]["call"]
        return [events[call - 1]] if latency_filters.archived(record, visible, {call}) else []

    logs = defaultdict(list)
    for e in visible:
        if e.get("service"):
            logs[e["service"]].append(e)
    for queries in logs.values():
        ordered = sorted(queries, key=_query_order)
        for e in queries:
            if e["status"] in ("error", "no_data"):
                e["follow_up"] = next(
                    (
                        q["call"]
                        for q in ordered
                        if e.get("target") and e["call"] not in blocked and q["call"] not in blocked
                        and sources[q["call"]] == sources[e["call"]]
                        and q["turn"] >= e["visible_from"]
                        and q["status"] == "success"
                    ),
                    None,
                )
    # Both edits replace a single claim. A second claim on the same
    # service (even a specific Pod) needs joint review.
    service_claims = Counter(
        svc
        for section in ("root_causes", "not_causes")
        for item in (report or {}).get(section, [])
        for svc in object_services(item["object"])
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
                    ("aggregate_acknowledged", r"聚合|Pod\s*(?:级|汇总)"),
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
                    q = [
                        e for e in scoped
                        if e["status"] in ("no_data", "error")
                        and not _covered(e, scoped, sources, log_args, coverage, blocked)
                    ]
                    if (
                        report.get("unexplained")
                        and q
                        and re.search(r"日志|logs?", reason, re.IGNORECASE)
                        and re.search(
                            r"(?:无|没有)(?:错误|异常|报错)|正常|Ready|Running", reason, re.IGNORECASE
                        )
                    ):
                        attempts = [
                            e for e in q
                            if e.get("target") and _reopen_request(e, log_args[e["call"]])
                        ]
                        relevant = any(svc in g["possible_dependencies"] for g in gaps)
                        unsupported = (
                            standalone
                            and relevant
                            and service_claims[svc] == 1
                            and len(report["unexplained"]) == 1
                            and _direct_wait(report["unexplained"][0])
                            and _log_only_exclusion(value, claim["services"])
                            and len(attempts) == len(scoped)
                            and len({sources[e["call"]] for e in attempts}) == 1
                            # Two dispatch turns may still precede both returns. Require a
                            # later decision that could already see an empty response.
                            and min(e["visible_from"] for e in attempts) <= max(e["turn"] for e in attempts)
                        )
                        # A call placed under a different service by the request alone
                        # might actually be a conflicting response for this service.
                        if unsupported and sources_known is None:
                            sources_known = linked and log_control.sources_known(record, events, log_args)
                        action = "reopen" if unsupported and sources_known else "check"
                        flag("empty_logs_exclusion", cid, attempts if unsupported else q, action, svc)
                continue
            cpu = [e for e in visible if e["tool"] == "boutique_pod_metrics" and e["status"] == "success"]
            if (
                claim["mechanism"] == "cpu"
                and cpu
                and re.search(r"sidecar|边车|log-shipper", reason, re.IGNORECASE)
            ):
                attribution = _has_sidecar_attribution(reason)
                if attribution:
                    claim["tags"].append("explicit_sidecar_cause")
                aligned = _sidecar_scope(cpu, queries, pod_ids, value["object"], service)
                safe = (
                    attribution
                    and standalone
                    and not report.get("unexplained")
                    and len(claim["services"]) == 1
                    and service_claims[service] == 1
                    and claim["role"] in ("primary", "secondary")
                    and claim["confidence"] in ("medium", "high")
                    and aligned
                    and _container_uncertainty(value.get("alternatives"))
                    and _standalone(value, {"object", "role", "cause", "mechanism", "confidence", "alternatives"})
                )
                scoped = [e for e in cpu if any(m["service"] == service for m in e["pod_cpu"])]
                flag("pod_container_scope", cid, scoped + aligned, "qualify" if safe else "check", service)
            if re.search(r"visa_electron|拒收.{0,4}卡|卡种校验|unacceptedcreditcard", reason, re.IGNORECASE):
                flag(
                    "refusal_baseline",
                    cid,
                    related("card_rejection", reason),
                    service=service,
                )
            if re.search(r"滚动更新|重建|发布|重启", reason) and re.search(
                r"短暂|瞬间|同一毫秒|一过性|约 ?[0-9]+ ?[s秒] ?内", reason
            ):
                flag(
                    "transient_scope",
                    cid,
                    related("http_500_burst", reason + " " + str(value.get("explains", ""))),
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
            if code := confidence.check(value, MECHANISMS):
                flag(code, cid, queries, service=service)
    if report and linked and not any(f["action"] == "abstain" for f in findings):
        from triage import log_assertions
        from triage.visible_claims import conflicts

        screen = {"state": "review", "turns": turns, "events": events}
        for index, fact in conflicts(record, screen, report, log_args).items():
            flag("visible_log_conflict", f"not_causes.{index}", [events[fact["call"] - 1]], service="frontend")
        checks = log_assertions.inspect(record, screen)
        for item in (checks or {}).get("items", []):
            if item["state"] == "refuted":
                flag("visible_log_conflict", item["claim"], [events[item["call"] - 1]], service="frontend")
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
