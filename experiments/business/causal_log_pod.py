"""Render the restricted loopback clock trial. No Kubernetes client."""

from pathlib import Path

from experiments.business.cfs_probe_pod import manifests as accounting

NAME = "clock-sequence"
ROLES = ("server", "client")


def manifests(namespace):
    ns, items = accounting(namespace)
    pod = items[0]
    for obj in (ns, pod):
        obj["metadata"]["labels"]["app.kubernetes.io/name"] = "clock-sequence"
    pod["metadata"]["name"] = NAME
    code = Path(__file__).with_name("causal_log_worker.py").read_text(encoding="utf8")
    for c, role in zip(pod["spec"]["containers"], ROLES, strict=True):
        c.update(
            name=role, command=["python", "-I", "-S", "-B", "-u", "-c", code, role]
        )
        for r in c["resources"].values():
            r["cpu"] = "100m"
    return ns, pod
