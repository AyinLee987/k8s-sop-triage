"""Render one isolated Pod for checking current and previous container logs."""

from . import restart_owner_pod

NAME = "receipt-sample"

_SERVER = """import time
for message in ("BUSINESS_EXIT_1", "BUSINESS_EXIT_2"):
    try:
        open("/state/" + message, "x").close()
    except FileExistsError:
        continue
    print(message)
    time.sleep(1.5)
    raise SystemExit(17)
print("BUSINESS_RECOVERED")
time.sleep(200)
"""

_HELPER = """import time
print("HELPER_RUNNING")
time.sleep(200)
"""


def render(namespace, mode):
    if type(mode) is not str or mode not in ("main", "single", "reverse"):
        raise ValueError("unexpected recovery log mode")
    ns, pods = restart_owner_pod.render(namespace, "log-shipper")
    pod = pods[0]
    pod["metadata"]["name"] = NAME
    spec = pod["spec"]
    server, helper = spec["containers"]
    server["command"][-1] = _SERVER
    helper["command"][-1] = _HELPER
    if mode == "single":
        spec["containers"] = [server]
    elif mode == "reverse":
        spec["containers"] = [helper, server]
    volumes = {v["name"]: v for v in spec["volumes"]}
    spec["volumes"] = [volumes[c["name"]] for c in spec["containers"]]
    return ns, pod
