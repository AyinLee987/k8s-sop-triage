"""Identify a narrow class of malformed log requests before the tool sees them.

No prompts, free text, call IDs, corrected JSON or query values enter the note.
The offline control is independent of the proposed punctuation change.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from triage import log_filter_guard, tool_evidence
from triage.boutique import SERVICES
from triage.frontend_failures import _ns, visible_log_pages
from triage.holmes_io import evidence_history, parse_object, reported_error
from triage.trajectory import _arguments, _dict, _list

HINT_MODE = "argument-hint-v1"
_HINT_PREFIX = "[日志参数复核] 请求已写 namespace，但 JSON 解析失败，未执行日志查询。"
_MISSING = 'Tool call failed: Missing param "namespace"'
_FIELDS = {"namespace", "pod_name", "filter", "exclude_filter", "start_time", "end_time", "limit"}
_WS = " \n\r\t"
_SLOT = re.compile(
    r'[{,][ \r\n\t]*"(filter|exclude_filter|start_time|end_time)"[ \r\n\t]*:([^{}",\\]*)(?=[,}])'
)
_PATTERN = re.compile(r"[a-zA-Z0-9_ -]+(?:\|[a-zA-Z0-9_ -]+)*")
_PLACEHOLDERS = {"null", "undefined", "nil", "none", "true", "false", "nan", "infinity", "-infinity"}


def _source(params):
    """All quote previews require the same complete Boutique log request and simple filters."""
    if not isinstance(params, dict) or params.keys() != _FIELDS or params["namespace"] != "boutique":
        return None
    if type(params["limit"]) is not int or not 1 <= params["limit"] <= 100:
        return None
    for key in ("filter", "exclude_filter"):
        v = params[key]
        if v in (None, ""):
            continue
        if not isinstance(v, str) or len(v) > 256 or not _PATTERN.fullmatch(v):
            return None
        if any(not s.strip() or s.strip().lower() in _PLACEHOLDERS for s in v.split("|")):
            return None
    pod = params["pod_name"]
    if isinstance(pod, str) and len(pod) <= 63:
        return next((s for s in SERVICES if re.fullmatch(re.escape(s) + r"(?:-[a-z0-9]+)*", pod)), None)


def _scope(params):
    """Keep existing dispatch, adoption and audit paths restricted to fixed windows."""
    if not (service := _source(params)):
        return None
    start, end = (_ns(params[k]) for k in ("start_time", "end_time"))
    if start is None or end is None or not 0 < end - start <= 900 * 10**9:
        return None
    return service


@dataclass(frozen=True)
class Problem:
    key: str
    service: str
    params: dict = field(repr=False)
    quoted: str | None = field(repr=False)


def diagnose(raw: str) -> Problem | None:
    """Use only the arguments as sent. Admit exactly one damaged scalar at the JSON error."""
    return _diagnose(raw, lookback=False)


def lookback_filter(raw: str) -> Problem | None:
    """Only for a separately requested preview. Never fill a missing or ambiguous bound."""
    return _diagnose(raw, lookback=True)


def lookback_pair(raw: str) -> Problem | None:
    """Identify the quote step only. Its result still contains a string end time."""
    return _diagnose(raw, lookback=True, expected_end="null")


def _diagnose(raw, *, lookback, expected_end=None):
    if not isinstance(raw, str) or len(raw) > 4096:
        return None
    try:
        json.loads(raw)
        return None
    except json.JSONDecodeError as error:
        pos = error.pos
    except (RecursionError, ValueError):
        return None
    for match in _SLOT.finditer(raw):
        start, end = match.span(2)
        if not start <= pos <= end:
            continue
        key, value = match[1], match[2].strip(_WS)
        if lookback and (not value or key not in ("filter", "exclude_filter")):
            return None
        if value and key in ("filter", "exclude_filter") and not re.match("[A-Za-z_]", value):
            return None
        if value.lower() in _PLACEHOLDERS:
            return None
        # A missing filter has no recoverable value. A null sentinel only validates
        # the rest of the object locally and is never offered as a correction.
        if not value and key not in ("filter", "exclude_filter"):
            return None
        start += len(match[2]) - len(match[2].lstrip(_WS))
        end = start + len(value)
        replacement = f'"{value}"' if value else "null"
        patched = raw[:start] + replacement + raw[end:]
        try:
            params = parse_object(patched)
        except (ValueError, RecursionError):
            return None
        if lookback:
            service = _source(params)
            start = params.get("start_time")
            if (
                not service
                or params["end_time"] != expected_end
                or not isinstance(start, str)
                or not re.fullmatch(r"-[1-9][0-9]{0,2}", start)
                or int(start) < -900
            ):
                return None
        else:
            service = _scope(params)
        if service and params[key] == (value or None):
            return Problem(key, service, params, patched if value else None)
    return None


def hint(problem):
    """Only a fixed explanation and a field name from the known schema may reach the model."""
    if not isinstance(problem, Problem) or problem.key not in (
        "filter",
        "exclude_filter",
        "start_time",
        "end_time",
    ):
        raise ValueError("unknown log argument")
    detail = (
        f"{problem.key} 的字符串值缺少双引号。若仍需查询，只补这对引号并保留其他参数。"
        if problem.quoted
        else f"{problem.key} 缺少值。请先核对筛选意图，不要猜值或原样重发。"
    )
    return _HINT_PREFIX + detail


def _namespace_reply(content, cid):
    """Require the entire visible error, including the tool identity if metadata is present."""
    prefix = "tool_call_metadata="
    body = content.strip()
    if body.startswith(prefix):
        try:
            _, end = json.JSONDecoder().raw_decode(body, len(prefix))
            if parse_object(body[len(prefix) : end]) != {"tool_name": "fetch_pod_logs", "tool_call_id": cid}:
                return False
        except (ValueError, RecursionError):
            return False
        body = body[end:].strip()
    return body == _MISSING + ":"


def marked(record):
    """Identify a declaration or a residual hint on the specific tool error, never arbitrary prose."""
    if "log_feedback_mode" in record:
        return True
    for name in ("messages", "conversation_history"):
        for msg in _list(record.get(name)):
            if _dict(msg).get("role") != "tool" or not isinstance(content := msg.get("content"), str):
                continue
            body, marker, _ = content.partition(_HINT_PREFIX)
            if marker and body.startswith("tool_call_metadata=") and _namespace_reply(body, msg.get("tool_call_id")):
                return True
    return False


def _controls(record, events, requests):
    """Later queries must agree with the tool's own parsed parameters and visible log target."""
    for event, body, footer in visible_log_pages(record, events, SERVICES):
        if not footer or not body.strip():
            continue
        call = record["tool_calls"][event["call"] - 1]
        result = call["result"]
        params = _arguments(requests[call["tool_call_id"]])
        if (
            _scope(params)
            and _scope(result.get("params"))
            and result["params"] == params
            and not reported_error(result.get("error"))
        ):
            yield event, params


def inspect(record, trace):
    if trace["state"] not in ("review", "no_flags"):
        return None
    return _inspect_events(record, trace["events"])


def _inspect_events(record, events):
    """Read only previously aligned events. Report eligibility belongs to the caller."""
    problems = [e for e in events if e.get("invalid_arguments") and e["status"] == "error"]
    if not problems:
        return None
    requests, replies = {}, {}
    messages = evidence_history(record)
    if not messages:
        return None
    for message in messages:
        msg = _dict(message)
        if msg.get("role") == "assistant":
            for req in _list(msg.get("tool_calls")):
                requests[req["id"]] = req
        if msg.get("role") == "tool":
            replies[msg["tool_call_id"]] = msg
    controls = sorted(
        _controls(record, events, requests), key=lambda pair: (pair[0]["turn"], pair[0]["call"])
    )
    rows = []
    for event in sorted(problems, key=lambda e: (e["turn"], e["call"])):
        call = record["tool_calls"][event["call"] - 1]
        cid, result = call["tool_call_id"], call["result"]
        reply = replies[cid]
        if (
            result.get("params") != {}
            or result.get("error") != _MISSING
            or result.get("status") != "error"
            or not all(tool_evidence.agrees_with_error(e, _MISSING) for e in (reply, call, result))
        ):
            continue
        problem = diagnose(requests[cid]["function"].get("arguments"))
        if problem is None:
            continue
        content = reply["content"]
        suffix = hint(problem)
        hinted = record.get("log_feedback_mode") == HINT_MODE and content.endswith(suffix)
        if hinted:
            content = content[: -len(suffix)]
            if not content.endswith(":\n\n") or not content.startswith("tool_call_metadata="):
                continue
        if not _namespace_reply(content, cid):
            continue
        warning = log_filter_guard._warning(problem.params, problem.key) if problem.quoted else None
        matches = []
        for other, params in controls:
            if other["turn"] < event["visible_from"] or params["pod_name"] != problem.params["pod_name"]:
                continue
            changed = sorted(
                k for k in _FIELDS if params[k] != problem.params[k] and (problem.quoted or k != problem.key)
            )
            matches.append(
                {
                    "call": other["call"],
                    "turn": other["turn"],
                    "visible_from": other["visible_from"],
                    "changed": changed,
                    "exact": bool(problem.quoted and not changed),
                }
            )
        rows.append(
            {
                "call": event["call"],
                "turn": event["turn"],
                "visible_from": event["visible_from"],
                "service": problem.service,
                "field": problem.key,
                "defect": "unquoted" if problem.quoted else "missing_value",
                "comparisons": matches,
                **({"filter_warning": warning} if warning else {}),
                **({"feedback": HINT_MODE} if hinted else {}),
            }
        )
    return {"version": 1, "rows": rows} if rows else None


def markdown(view):
    lines = ["## 日志查询的请求与返回", ""]
    for row in view["rows"]:
        key = row["field"]
        defect = (
            f"给 {key} 的值补一对双引号即可解析"
            if row["defect"] == "unquoted"
            else f"{key} 没有值，需确认筛选意图，不能代填"
        )
        lines.append(
            f"- 第 {row['turn']} 轮 #{row['call']} 查询 {row['service']}。{defect}。"
            f"原请求已写 namespace。第 {row['visible_from']} 轮可见缺少 namespace 的报错，工具记录的参数为空对象。"
        )
        if warning := row.get("filter_warning"):
            lines.append("  - " + log_filter_guard.describe(warning))
        if row.get("feedback") == HINT_MODE:
            lines.append("  - 工具回复中附有与原请求对应的参数提示。仅能核实已写入消息，不能推断模型采纳。")
        if not row["comparisons"]:
            lines.append("  - 没有找到符合对照条件的后续同 Pod 日志。")
        for item in row["comparisons"]:
            if item["exact"]:
                note = "与补引号后的全部参数相同"
            elif row["defect"] == "missing_value":
                note = "原缺失值无法核对" + (
                    "，另改了 " + "、".join(item["changed"]) if item["changed"] else ""
                )
            else:
                note = "另改了 " + "、".join(item["changed"])
            lines.append(
                f"  - 第 {item['turn']} 轮 #{item['call']} {note}。第 {item['visible_from']} 轮可见日志。"
            )
    return "\n".join(lines) + "\n"
