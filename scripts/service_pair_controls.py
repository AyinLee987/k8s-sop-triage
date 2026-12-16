"""Exercise two fixed single-service reads on synthetic API responses using pinned Holmes and jq."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_dispatch, endpoint_controls
from scripts import log_arguments_repro as upstream
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import coach_feedback, holmes_io, service_preview, service_requirements

# An independent contract for every allowed name. Never run a recorded expression.
_PORTS = {
    "frontend": ("http", 80, 8080),
    "frontend-external": ("http", 80, 8080),
    "emailservice": ("grpc", 5000, 8080),
    "shippingservice": ("grpc", 50051, 50051),
    "paymentservice": ("grpc", 50051, 50051),
    "adservice": ("grpc", 9555, 9555),
    "checkoutservice": ("grpc", 5050, 5050),
    "currencyservice": ("grpc", 7000, 7000),
    "recommendationservice": ("grpc", 8080, 8080),
    "cartservice": ("grpc", 7070, 7070),
    "productcatalogservice": ("grpc", 3550, 3550),
    "redis-cart": ("tcp-redis", 6379, 6379),
}
_EXPRESSIONS = {
    "services": ".items[] | {name:.metadata.name,selector:.spec.selector,ports:[.spec.ports[]? | {name,protocol,port,targetPort}]}",
    "endpointslices": '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],members:[.endpoints[]? | {addresses:.addresses,ready:.conditions.ready}],ports:[.ports[]? | {name,protocol,port}]}',
}
_STUB = r"""
kubectl() {
    printf '%s\0' "$@" >> invoked
    case "$1 $2" in
        "api-resources --no-headers")
            echo 'services svc v1 true Service'
            echo 'endpointslices discovery.k8s.io/v1 true EndpointSlice'
            ;;
        "get --raw")
            if [[ $3 == *'&continue='* ]]; then cat second; else cat first; fi
            ;;
        *) return 2 ;;
    esac
}
"""


def _require(ok):
    if not ok:
        raise ValueError("unexpected paired query control")


def _fixed(name, kind):
    _require(name in _PORTS and kind in _EXPRESSIONS)
    return {
        "namespace": "boutique",
        "kind": kind,
        "jq_expr": _EXPRESSIONS[kind],
        "field_selector": "metadata.name=" + name if kind == "services" else None,
        "label_selector": "kubernetes.io/service-name=" + name if kind == "endpointslices" else None,
    }


def _path(name, kind):
    if kind == "services":
        return "/api/v1/namespaces/boutique/services?limit=500&fieldSelector=metadata.name%3D" + name
    return (
        "/apis/discovery.k8s.io/v1/namespaces/boutique/endpointslices?limit=500"
        "&labelSelector=kubernetes.io%2Fservice-name%3D" + name
    )


def _fixtures(name, mode):
    title, number, target = _PORTS[name]
    app = "frontend" if name == "frontend-external" else name
    svc = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"namespace": "boutique", "name": name},
        "spec": {
            "selector": {"app": app},
            "ports": [{"port": number, "targetPort": target, "protocol": "TCP", "name": title}],
        },
    }
    s = {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "addressType": "IPv4",
        "metadata": {
            "namespace": "boutique",
            "name": name + "-first",
            "labels": {"kubernetes.io/service-name": name},
        },
        "endpoints": [{"addresses": ["192.0.2.1"], "conditions": {"ready": True}}],
        "ports": [{"port": target, "protocol": "TCP", "name": title}],
    }
    pages = [[s]]
    if mode == "selector":
        svc["spec"]["selector"]["app"] = "paymentservice"
    elif mode == "service_target":
        svc["spec"]["ports"][0]["targetPort"] = number
    elif mode == "missing_name":
        del s["ports"][0]["name"]
    elif mode == "unknown_ready":
        s["endpoints"][0]["conditions"] = {}
    elif mode == "public_port":
        s["ports"][0]["port"] = number
    elif mode == "split":
        s["ports"].append({**s["ports"][0], "name": "other"})
        s["ports"][0]["port"] = number
    elif mode in ("other_slice", "second_page"):
        other = deepcopy(s)
        other["metadata"]["name"] = name + "-second"
        other["endpoints"][0]["addresses"] = ["192.0.2.2"]
        s["ports"][0]["port"] = number
        other["endpoints"][0]["conditions"]["ready"] = False
        if mode == "other_slice":
            pages[0].append(other)
        else:
            pages.append([other])
    else:
        _require(mode == "aligned")
    return {"services": [[svc]], "endpointslices": pages}


def _reply(folder, template, name, kind, pages, params):
    fixed = _fixed(name, kind)
    _require(holmes_io._same_json(queries._compact(fixed), params))
    args = {k: v if v is not None else "" for k, v in fixed.items()}
    args['namespace if namespace is string else ""'] = args.pop("namespace")
    script = table._substitute(template, args)
    url = _path(name, kind)
    argv = ["api-resources", "--no-headers", "get", "--raw", url]
    _require(len(pages) in (1, 2))
    with tempfile.TemporaryDirectory(dir=folder) as cwd:
        path = Path(cwd)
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
        _require((path / "invoked").read_bytes() == b"".join(x.encode() + b"\0" for x in argv))
    output = process.stdout.decode("utf8").rstrip("\n")
    data = holmes_io.parse_object(output)
    _require(
        not data["stderr"]
        and not data["notes"]
        and data["matches_found"] == data["total_items_processed"] == sum(map(len, pages))
    )
    return output


def _dispatch(api, folder, template, name, resource, pages):
    draft = service_preview._request(name, resource)
    fixed = _fixed(name, resource)
    tool_name = "kubernetes_jq_query"
    _require(holmes_io._same_json(draft, {"name": tool_name, "arguments": fixed}))
    request = {"id": resource, "function": {"name": tool_name, "arguments": json.dumps(fixed)}}
    tool = api.tool_type(
        name=tool_name,
        parameters={k: {"type": "string", "required": k in ("kind", "jq_expr")} for k in fixed},
        get_parameterized_one_liner=lambda _: "",
    )
    reached = []

    def invoke(params, context):
        _require(context.tool_name == tool_name and context.tool_call_id == resource)
        reached.append(resource)
        data = _reply(folder, template, name, resource, pages, params)
        return api.structured_type(status="success", params=params, data=data)

    tool._invoke = invoke
    session = api.invoke.__self__
    executor = session.tool_executor
    original = executor.get_tool_by_name
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    executor.get_tool_by_name = lambda *a, **kw: tool
    try:
        call = session._invoke_llm_tool_call(coach_dispatch._worker(request), [], trace_span=span)
        _require(reached == [resource] and call.result.status.value == "success" and not call.result.error)
        reply, receipt = call.to_llm_message(), call.to_client_dict()
        _require(coach_feedback.bound(request, reply, receipt))
        return request, reply, receipt
    finally:
        executor.get_tool_by_name = original


def _observe(pair, reverse):
    # Both calls are issued together. Archive order is deliberately
    # independent of the order in which messages reach the assistant.
    final = '{"root_causes":[]}'
    messages = [{"role": "assistant", "tool_calls": [x[0] for x in pair]}]
    messages.extend(x[1] for x in (reversed(pair) if reverse else pair))
    messages.append({"role": "assistant", "content": final})
    raw = {
        "messages": messages,
        "result": final,
        "tool_calls": [x[2] for x in (pair if reverse else reversed(pair))],
        "prompt_version": "v4",
    }
    view = service_requirements.inspect(raw)
    _require(view["state"] == "ready")
    (page,) = view["pages"]
    _require(page["state"] == "checked" and page["call"] == (2 if reverse else 1) and page["visible_from"] == 2)
    (item,) = page["items"]
    current = item["first"]
    _require(current["service_calls"] == [1 if reverse else 2] and not item["later"])
    return {
        "service": item["service"],
        **{k: current[k] for k in ("selector", "mapping", "need", "observed_matches")},
    }


def _case(api, folder, template, name, mode):
    batches = _fixtures(name, mode)
    pair = [_dispatch(api, folder, template, name, k, pages) for k, pages in batches.items()]
    ordered, reverse = (_observe(pair, r) for r in (False, True))
    _require(ordered == reverse)
    return ordered, sum(len(pages) for pages in batches.values())


def _matrix():
    for name in _PORTS:
        yield name, "aligned", "matched", 1
    yield "shippingservice", "selector", "matched", 1
    yield "emailservice", "service_target", "review_mapping", None
    yield "frontend", "unknown_ready", "review_members", 0
    yield "frontend", "missing_name", "slice", 0
    for mode in ("public_port", "split", "other_slice", "second_page"):
        yield "frontend", mode, "review_difference", 0


def reproduce(source, jq):
    template = queries._templates(source)["jq"]
    api = coach_dispatch._dispatcher(source)
    cases = []
    reads = 0
    with table._sandbox(jq, query_tools=True) as folder:
        for name, mode, need, count in _matrix():
            row, checked_pages = _case(api, folder, template, name, mode)
            reads += checked_pages
            _require(
                row
                == {
                    "service": name,
                    "selector": "different" if mode == "selector" else "matches",
                    "mapping": "different" if mode == "service_target" else "verified",
                    "need": need,
                    "observed_matches": count,
                }
            )
            cases.append({"scenario": mode, **row})
    _require(not api.counts.errors)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": upstream.SHA,
        "jq_version": endpoint_controls._VERSION,
        "summary": {
            "cases": len(cases),
            "requests": len(cases) * 2,
            "page_reads": reads,
            "paired_orders": len(cases) * 2,
            "needs": dict(sorted(Counter(c["need"] for c in cases).items())),
        },
        "cases": cases,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "jq", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(args.source, args.jq)
        encoded = json.dumps(result, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(encoded)
    except Exception:  # noqa: BLE001 - keep upstream errors and paths private
        parser.exit(2, "Could not verify synthetic service queries.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
