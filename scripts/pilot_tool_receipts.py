"""R303 historical audit. Classify explicit tool rejections without a warning, grade or task ID."""

from __future__ import annotations

import json
import re

from triage import holmes_io as io
from triage import log_retry, log_target, query_arguments
from triage import tool_evidence as t
from triage.redecision import require

JQ = "kubernetes_jq_query"
TABLE = "kubernetes_tabular_query"
LOG = "fetch_pod_logs"
REJECT = frozenset(
    {"missing_parameter", "bad_time", "jq_runtime", "jq_syntax", "selector", "column"}
)
_RUNTIME = re.compile(r"jq expression failed\. jq: error \(at <stdin>:\d+\): .+")
_DENIED = re.compile(
    r"(?:kubectl get (?:[^\n]* )?failed\b[^\n]*)?Error from server \(Forbidden\): [^\n]+cannot list resource\b[^\n]*",
    re.IGNORECASE,
)


def _bind(name, source, saved):
    """Describe receipt linkage separately from the observed execution outcome."""
    try:
        sent = io.parse_object(source)
    except json.JSONDecodeError:
        require(saved == {} and name in (LOG, JQ, TABLE))
        return "unparsed"
    except ValueError:
        # A duplicate key cannot prove which expression was intended. Keep that
        # receipt as ambiguous even though the executed expression was echoed.
        pairs = json.loads(source, object_pairs_hook=list)
        require(name == JQ and source.lstrip().startswith("{"))
        require(
            [k for k, _ in pairs].count("jq_expr") == 2
            and len(pairs) == len(dict(pairs)) + 1
        )
        require(t.parameters_match(name, dict(pairs), saved))
        return "ambiguous"
    if t.parameters_match(name, sent, saved):
        return "direct"
    if (
        name == TABLE
        and sent.get("namespace", False) is None
        and "namespace" not in saved
    ):
        require(
            t.parameters_match(
                name, {k: v for k, v in sent.items() if k != "namespace"}, saved
            )
        )
        return "null_omitted"
    require(
        name == LOG
        and t.parameters_match(name, io.parse_object(sent.pop("arguments")), saved)
    )
    require(t.parameters_match(name, sent, saved))
    return "same_nested"


def _query(name, data, *, unparsed=False):
    doc = io.parse_object(data)
    values, count = ("results", "matches_found") if name == JQ else ("rows", "count")
    require(
        isinstance(doc[values], list)
        and type(doc[count]) is int
        and doc[count] == len(doc[values])
    )
    require(isinstance(doc["notes"], list))
    err = doc["stderr"]
    if unparsed:
        require(not doc[count] and not doc["notes"] and isinstance(err, str))
        if name == JQ:
            require(
                type(doc["total_items_processed"]) is int
                and doc["total_items_processed"] == 0
            )
            require(
                err.strip()
                in ("Unable to find resource kind", "Unable to find resource kind ''.")
            )
        else:
            require(
                doc["header"] is None
                and err.strip() == 'error: the server doesn\'t have a resource type ""'
            )
        return "missing_parameter"
    if err is None or err == "":
        return "empty" if not doc[count] else "returned"
    require(isinstance(err, str))
    text = err.strip()
    if doc[count] or not text:
        return "unresolved"
    if _DENIED.fullmatch(text):
        return "permission"
    if name == JQ:
        if text.startswith("Unable to find resource kind "):
            return "unresolved_resource"
        if _RUNTIME.fullmatch(text):
            return "jq_runtime"
        if text.startswith("jq expression failed. jq: error: syntax error,"):
            return "jq_syntax"
    if name == TABLE:
        if re.match(
            r"^error: (?:invalid array index|array index out of bounds)\b",
            text,
            re.IGNORECASE,
        ):
            return "column"
        # Do not recognize an apparent error inside a quoted selector value.
        masked = re.sub(r'"(?:[^"\\]|\\.)*"', "X", text)
        if re.fullmatch(
            r"Error from server \(BadRequest\): (?:[^\"'\n]*: )?invalid selector(?::.*)?",
            masked,
            re.IGNORECASE,
        ):
            return "selector"
    return "unresolved"


def _outer_failure(call, req, reply, body, link):
    result = call["result"]
    err = result["error"]
    require(isinstance(err, str) and err and result.get("data") in ("", None))
    require(body == err.replace("\r\n", "\n") + ":\n\n")
    if log_target.not_found(call, req, reply):
        return "missing_pod"
    require(all(t.agrees_with_error(part, err) for part in (call, result, reply)))
    if err == log_retry.REPEAT_TEXT:
        return "repeat"
    if call["tool_name"] == LOG:
        if err == "Error fetching logs: Unknown string format: null":
            return "bad_time"
        if err == 'Tool call failed: Missing param "namespace"' and link == "unparsed":
            return "missing_parameter"
    return "unresolved"


def receipt(call, req, reply):
    require(query_arguments.receipt_consistent(call, req, reply))
    result = call["result"]
    name = call["tool_name"]
    saved = result["params"]
    link = _bind(name, req["function"]["arguments"], saved)
    if not saved:
        require(reply["content"].startswith("tool_call_metadata="))
    problem, body = t.unpack(
        reply["content"],
        saved,
        req["id"],
        name,
        require_echo=bool(saved),
        exact_echo=True,
    )
    require(problem is None)
    status = result["status"]
    if status == "error":
        outcome = _outer_failure(call, req, reply, body, link)
    else:
        require(not t.result_problem(call, saved, message=reply))
        if link == "unparsed":
            require(name in (JQ, TABLE) and status == "success")
        require(
            isinstance(result["data"], str)
            and body == result["data"].replace("\r\n", "\n")
        )
        if name in (JQ, TABLE):
            outcome = _query(name, body, unparsed=link == "unparsed")
        else:
            outcome = "no_data" if status == "no_data" else "returned"
    return {"status": status, "outcome": outcome, "link": link}


def audit(history, calls):
    req, reply = io.completed_tools(history)
    by_id = {c["tool_call_id"]: c for c in calls}
    require(req.keys() == reply.keys() == by_id.keys() and len(req) == len(calls))
    rows = []
    turn = 0
    for m in history:
        if m["role"] != "assistant":
            continue
        turn += 1
        for q in m.get("tool_calls") or ():
            cid = q["id"]
            result = receipt(by_id[cid], q, reply[cid])
            rows.append({"turn": turn, "issued": len(rows) + 1, **result})
    require(len(rows) == len(calls))
    return rows
