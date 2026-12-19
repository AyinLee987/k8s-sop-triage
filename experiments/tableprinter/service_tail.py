"""Direct client check: the second port alone changes. No author or cluster inputs."""

from __future__ import annotations

import json

if __package__:
    from .service_pairs import _isolated, _service
else:
    from service_pairs import _isolated, _service


def _run(server, invoke):
    service = _service("cartservice", "cartservice", "cartservice")
    ports = service["spec"]["ports"]
    server.name = None
    server.rows = [service]

    def read(index):
        columns = f"NAME:.metadata.name,NAMES:.spec.ports[{index}].name,PORTS:.spec.ports[{index}].port"
        server.reads = []
        result = invoke("get", "services", "-n", "boutique", "-o", "custom-columns=" + columns)
        if server.errors or server.reads != [1] or result.returncode or result.stderr:
            raise RuntimeError("unexpected response from fixed local Service")
        header, values = result.stdout.splitlines()
        if header.split() != ["NAME", "NAMES", "PORTS"] or values.split()[0] != "cartservice":
            raise RuntimeError("unexpected table shape")
        return result.stdout

    def compare():
        empty, first, star = (read(index) for index in ("", "0", "*"))
        if empty != first:
            raise RuntimeError("unexpected empty-index behavior")
        return empty, star

    only, all_ports = compare()
    if only != all_ports or only.splitlines()[1].split()[1:] != ["grpc", "50051"]:
        raise RuntimeError("one-port control failed")
    ports.insert(0, {"name": "metrics", "port": 9090, "targetPort": 9090, "protocol": "TCP"})
    before, baseline = compare()
    ports[1]["port"] = 50052
    after, changed = compare()
    if (
        before != after
        or before.splitlines()[1].split()[1:] != ["metrics", "9090"]
        or baseline.splitlines()[1].split()[1:] != ["metrics,grpc", "9090,50051"]
        or changed != baseline.replace("50051", "50052")
    ):
        raise RuntimeError("second-port contrast failed")
    # A legal single-item lookup cannot hide a malformed second projection.
    matched = 0
    for suffix in ("", ".port", ".name", ".protocol", ".targetPort"):
        good, bad = "P:.spec.ports[]" + suffix, "A:[.spec.selector.app]"
        for columns in (good + "," + bad, bad + "," + good):
            server.reads = []
            result = invoke("get", "services", "-n", "boutique", "-o", "custom-columns=" + columns)
            if (
                server.errors
                or server.reads != [1]
                or result.returncode != 1
                or result.stderr.strip() != "error: invalid array index .spec.selector.app"
            ):
                raise RuntimeError("unexpected mixed-column response")
            matched += 1
    return {
        "mixed_diagnostics": matched,
        "single": only,
        "empty_before_and_after": before,
        "wildcard_before": baseline,
        "wildcard_after": changed,
    }


if __name__ == "__main__":
    print(json.dumps(_isolated(_run), indent=2))
