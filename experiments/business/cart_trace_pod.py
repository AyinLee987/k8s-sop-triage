"""Opt in only a new disposable Pod to its own in-Pod trace sink."""

from pathlib import Path

from experiments.business import cart_priority_pod as priority

NAME = "cart-client-trace"
WORKER = Path(__file__).with_name("cart_trace_worker.py")


def render(namespace, order):
    ns, pod = priority.render(namespace, order)
    for m in (ns, pod):
        m["metadata"]["labels"]["study"] = NAME
    pod["metadata"]["name"] = NAME
    server, reader = pod["spec"]["containers"]
    env = {entry["name"]: entry["value"] for entry in server["env"]}
    env.update(
        ENABLE_TRACING="1",
        COLLECTOR_SERVICE_ADDR="127.0.0.1:14317",
        OTEL_SERVICE_NAME="frontend",
    )
    server["env"] = [{"name": k, "value": v} for k, v in env.items()]
    reader["command"] = [
        "python",
        "-B",
        "-u",
        "-c",
        WORKER.read_text(encoding="utf8"),
        order,
    ]
    return ns, pod
