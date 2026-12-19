"""Private runner for pinned Holmes query scripts and canned page responses. No cluster client."""

from __future__ import annotations

import json
import subprocess
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from scripts import coach_dispatch
from scripts import log_arguments_repro as upstream
from scripts import table_selector_controls as table
from triage import coach_feedback, holmes_io

_STUB = r"""
kubectl() {
    printf '%s\0' "$@" >> invoked
    case "$1 $2" in
        "api-resources --no-headers")
            echo 'deployments deploy apps/v1 true Deployment'
            echo 'replicasets rs apps/v1 true ReplicaSet'
            echo 'services svc v1 true Service'
            echo 'endpointslices discovery.k8s.io/v1 true EndpointSlice'
            ;;
        "get --raw")
            if [[ $3 == *'&continue='* ]]; then
                if [[ -f timeout ]]; then echo "synthetic read timeout" >&2; return 1; fi
                cat second
            else
                cat first
            fi
            ;;
        *) return 2 ;;
    esac
}
"""


def _require(ok):
    if not ok:
        raise ValueError("unexpected paged query control")


def _capture(folder, template, fixed, url, pages, *, fail_second=False):
    """Callers verify an exact built-in request before entering the isolated bash harness."""
    args = {k: v if v is not None else "" for k, v in fixed.items()}
    args['namespace if namespace is string else ""'] = args.pop("namespace")
    script = table._substitute(template, args)
    argv = ["api-resources", "--no-headers", "get", "--raw", url]
    _require(len(pages) in (1, 2))
    _require(type(fail_second) is bool and (not fail_second or len(pages) == 2))
    with tempfile.TemporaryDirectory(dir=folder) as cwd:
        path = Path(cwd)
        if fail_second:
            (path / "timeout").touch(exist_ok=False)
        for i, rows in enumerate(pages):
            headers = {"continue": "next+/="} if i == 0 and len(pages) == 2 else {}
            (path / ("second" if i else "first")).write_text(
                json.dumps({"metadata": headers, "items": rows}), encoding="utf8"
            )
            if i:
                argv.extend(["get", "--raw", url + "&continue=next%2B%2F%3D"])
        process = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-s"],
            input=(_STUB + script).encode(),
            env={"PATH": str(folder), "HOME": cwd, "TMPDIR": cwd, "LANG": "C"},
            cwd=cwd,
            timeout=10,
            capture_output=True,
            check=True,
        )
        _require(not process.stderr)
        recorded = (path / "invoked").read_bytes()
    expected = b"".join(x.encode() + b"\0" for x in argv)
    first = b"".join(x.encode() + b"\0" for x in argv[:5])
    _require(recorded in (first, expected))
    return process.stdout.decode("utf8").rstrip("\n"), 1 if recorded == first else 2


def reply(folder, template, fixed, url, pages, *, wrapped=False):
    output, reads = _capture(folder, template, fixed, url, pages)
    _require(reads == len(pages))
    data = holmes_io.parse_object(output)
    _require(
        not data["stderr"]
        and not data["notes"]
        and data["total_items_processed"] == sum(map(len, pages))
        and data["matches_found"] == len(data["results"])
    )
    if wrapped:
        _require(len(pages) == data["matches_found"] == 1 and isinstance(data["results"][0], list))
        _require(len(data["results"][0]) == data["total_items_processed"])
    else:
        _require(data["matches_found"] == data["total_items_processed"])
    return output


def dispatch(api, fixed, reply_for, *, history=None, call_id=None, omit_null_selectors=False):
    tool_name = "kubernetes_jq_query"
    resource = call_id or fixed["kind"]
    # Keep the tool's parameter schema constant. Only change what the assistant sent.
    sent = fixed
    if omit_null_selectors:
        sent = {
            k: v for k, v in fixed.items() if k not in ("label_selector", "field_selector") or v is not None
        }
        _require(len(sent) + 1 == len(fixed))
    request = {"id": resource, "function": {"name": tool_name, "arguments": json.dumps(sent)}}
    tool = api.tool_type(
        name=tool_name,
        parameters={k: {"type": "string", "required": k in ("kind", "jq_expr")} for k in fixed},
        get_parameterized_one_liner=lambda _: "",
    )
    reached = []

    def invoke(params, context):
        _require(context.tool_name == tool_name and context.tool_call_id == resource)
        reached.append(resource)
        data = reply_for(params)
        return api.structured_type(status="success", params=params, data=data)

    tool._invoke = invoke
    session = api.invoke.__self__
    executor = session.tool_executor
    original = executor.get_tool_by_name
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    executor.get_tool_by_name = lambda *a, **kw: tool
    try:
        prior = [] if history is None else history
        call = session._invoke_llm_tool_call(coach_dispatch._worker(request), prior, trace_span=span)
        _require(reached == [resource] and call.result.status.value == "success" and not call.result.error)
        reply, receipt = call.to_llm_message(), call.to_client_dict()
        _require(coach_feedback.bound(request, reply, receipt))
        return request, reply, receipt
    finally:
        executor.get_tool_by_name = original
