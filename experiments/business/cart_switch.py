"""R377. Opt-in loopback trace sink and one-shot cart clients for a disposable copy."""

import inspect
import secrets

from experiments.business import cart_limit_copy as copy
from experiments.business import cart_limit_probe as client
from experiments.business import cart_trace_worker as stub
from experiments.business import recommendation_probe_pod as base
from experiments.business import slow_probe
from scripts.cart_trace_trial import require, valid

COUNT = 24
PERIOD = 1_837_000_000
SINK = "cart-observer"
METHODS = ("POST", "GET")


def generate():
    # One upstream parent per HTTP request, paired by the private client's ledger.
    ledger = [
        [[secrets.token_hex(16), secrets.token_hex(8)] for _ in METHODS]
        for _ in range(1 + COUNT * 8)
    ]
    verify(ledger)
    return ledger


def verify(ledger):
    require(len(ledger) == 1 + COUNT * 8 and all(len(row) == 2 for row in ledger))
    requests = [x for row in ledger for x in row]
    require(all(valid(t, 32) and valid(p) for t, p in requests))
    require(all(len(set(col)) == len(requests) for col in zip(*requests, strict=True)))


def _collector(allowed):
    import json
    from concurrent.futures import ThreadPoolExecutor

    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as otlp

    def receive(request, context):
        for rs in request.resource_spans:
            service = attributes(rs.resource.attributes, ["service.name"]).get(
                "service.name"
            )
            for scope in rs.scope_spans:
                for s in scope.spans:
                    tid = s.trace_id.hex()
                    if tid not in allowed:
                        continue
                    record = {
                        "trace": tid,
                        "id": s.span_id.hex(),
                        "parent": s.parent_span_id.hex(),
                        "service": service,
                        "kind": s.kind,
                        "name": s.name,
                        "status": s.status.code,
                        "start": s.start_time_unix_nano,
                        "end": s.end_time_unix_nano,
                        "attrs": attributes(s.attributes, KEYS),
                        "lost": s.dropped_attributes_count,
                    }
                    print(json.dumps(record, separators=(",", ":")), flush=True)
        return otlp.ExportTraceServiceResponse()

    server = grpc.server(ThreadPoolExecutor(max_workers=1))
    handler = grpc.unary_unary_rpc_method_handler(
        receive,
        request_deserializer=otlp.ExportTraceServiceRequest.FromString,
        response_serializer=otlp.ExportTraceServiceResponse.SerializeToString,
    )
    server.add_generic_rpc_handlers(
        (
            grpc.method_handlers_generic_handler(
                "opentelemetry.proto.collector.trace.v1.TraceService",
                {"Export": handler},
            ),
        )
    )
    if server.add_insecure_port("127.0.0.1:14317") != 14317:
        raise RuntimeError("private collector unavailable")
    server.start()
    print("ready", flush=True)
    server.wait_for_termination()


# Names supplied in the generated standalone module.
attributes, KEYS = stub.attributes, stub.KEYS


def render(ns, ledger):
    verify(ledger)
    namespace, items, changes, symptom = copy.render(ns)
    (target,) = [
        o
        for o in items
        if o["kind"] == "Deployment" and o["metadata"]["name"] == "frontend"
    ]
    containers = target["spec"]["template"]["spec"]["containers"]
    (server,) = containers
    settings = {
        "ENABLE_TRACING": "1",
        "COLLECTOR_SERVICE_ADDR": "127.0.0.1:14317",
        "OTEL_SERVICE_NAME": "frontend",
        "OTEL_BSP_SCHEDULE_DELAY": "500",
    }
    server["env"] = [v for v in server["env"] if v["name"] not in settings] + [
        {"name": k, "value": v} for k, v in settings.items()
    ]
    keys = [t for row in ledger for t, _ in row]
    text = (
        inspect.getsource(attributes)
        + f"\nKEYS={KEYS!r}\n"
        + inspect.getsource(_collector)
        + f"\n_collector(set({keys!r}))\n"
    )
    compile(text, "sink", "exec")
    containers.append(
        {
            "image": base.IMAGE,
            "name": SINK,
            "imagePullPolicy": "Never",
            "securityContext": base._server()["securityContext"],
            "command": ["python", "-B", "-u", "-c", text],
            "resources": {
                "requests": {"cpu": "50m", "memory": "64Mi"},
                "limits": {"cpu": "400m", "memory": "192Mi"},
            },
        }
    )
    return namespace, items, changes, symptom


def pod(ns, stage, image, ledger):
    verify(ledger)
    require(type(stage) is int and 0 <= stage <= 8)
    spec = slow_probe.pod(ns, stage or 1, image)
    if not stage:
        spec["metadata"]["name"] = "slow-probe-0"
    visits = (
        ledger[1 + (stage - 1) * COUNT : 1 + stage * COUNT] if stage else ledger[:1]
    )
    text = inspect.getsource(client._worker)
    marker = '        headers = {**cookie, "Content-Type": "application/x-www-form-urlencoded"}'
    require(text.count(marker) == 1)
    text = text.replace(
        marker,
        marker
        + """
        (a,b),(c,d)=visits[seq-1]
        headers["traceparent"]=f"00-{a}-{b}-01"
        cookie["traceparent"]=f"00-{c}-{d}-01"
""",
    )
    text += f"\nvisits={visits!r}\n_worker({len(visits)},{PERIOD})\n"
    compile(text, "probe", "exec")
    spec["spec"]["containers"][0]["command"][-1] = text
    return spec
