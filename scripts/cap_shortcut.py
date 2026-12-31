"""R354. Read only CPU declarations and replica counts. No shell or Kubernetes client."""

import re
from copy import deepcopy
from pathlib import Path

import yaml

from scripts import release_receipts as source
from triage.holmes_io import parse_object

h, need = source.h, source.need
BASE = Path(__file__).resolve().parents[1]
DOC = source.DOC.with_name("CAP_CHOICES.json")
DIGEST = "ca327a429adb23d80b993a4b8c8536e9de34a8adb7b6f6f536f180ea5a8cbf45"
CAP = 30
EXTRA = [f"FV0{i}" for i in range(1, 8)]


def milli(cfg):
    limits = cfg.get("resources", {}).get("limits", {})
    if "cpu" not in limits:
        return None
    text = limits["cpu"]
    need(type(text) is str and re.fullmatch(r"[1-9][0-9]*m", text))
    return int(text[:-1])


def units(items):
    rows = {c["name"]: milli(c) for c in items}
    need(len(rows) == len(items) and rows)
    return dict(sorted(rows.items()))


def baseline():
    result = {}
    for filename in ("kubernetes-manifests-v0.10.3.yaml", "ambient-v4.yaml"):
        for doc in yaml.safe_load_all(
            (BASE / "boutique" / filename).read_text(encoding="utf8")
        ):
            if not doc or doc["kind"] != "Deployment":
                continue
            spec = doc["spec"]
            name = doc["metadata"]["name"]
            need(name not in result and spec.get("replicas", 1) == 1)
            result[name] = units(spec["template"]["spec"]["containers"])
    need(sorted(result) == source.inp.NAMES)
    return dict(sorted(result.items()))


def steps(case):
    """The YAML answer fields may refer to other cases. Never parse or expand those anchors."""
    need(re.fullmatch("F[LV][0-9]{2}", case))
    rows = []
    found = False
    with (BASE / "scenarios/boutique_v4.yaml").open(encoding="utf8") as fp:
        for line in fp:
            if line.startswith("- id: FT"):
                break
            if line.startswith("- id: "):
                found = line.strip() == "- id: " + case
            if found:
                if line.rstrip() == "  confirm:":
                    break
                if rows or line.rstrip() == "  inject:":
                    rows.append(line)
    need(rows and rows[0].strip() == "inject:")
    return yaml.safe_load("".join(rows))["inject"]


def project(original, changes):
    """Support only the locked bank's strategic container merge and scale operations."""
    caps = deepcopy(original)
    off = set()
    for item in changes:
        if set(item) == {"sleep"}:
            continue
        command = item["kubectl"]
        if command[:2] == ["apply", "-f"]:
            need(
                len(command) == 3
                and command[2].startswith(
                    "{repo}/scenarios/netem/injector-boutique-v4-"
                )
            )
            continue
        need(command[0] == "-n")
        target = command[2:4]
        if command[1] == "infra-tools":
            need(target[0] in ("delete", "wait"))
            continue
        need(command[1] == "{ns}")
        if target in (["rollout", "status"], ["delete", "pod"]):
            continue
        if command[2] == "scale":
            name = command[3].removeprefix("deployment/")
            need(
                command[3] == "deployment/" + name
                and name in caps
                and command[4:] == ["--replicas=0"]
            )
            off.add(name)
            continue
        need(len(command) == 8 and command[2] == "patch" and command[6] == "-p")
        body = parse_object(command[7])
        if command[3] == "service":
            need(set(body["spec"]) == {"selector"})
            continue
        need(command[3] == "deployment" and command[5] == "--type=strategic")
        name = command[4]
        template = body["spec"]
        need(set(template) == {"template"} and name in caps)
        containers = template["template"]["spec"]["containers"]
        need(len({v["name"] for v in containers}) == len(containers))
        for row in containers:
            key = row["name"]
            need("$patch" not in row)
            if key not in caps[name] or "cpu" in row.get("resources", {}).get(
                "limits", {}
            ):
                caps[name][key] = milli(row)
    return {
        n: dict(sorted(v.items())) for n, v in sorted(caps.items()) if n not in off
    }, sorted(off)


def measured(folder, item):
    """Use the unique Pod inventory already bound to the R353 prefix."""
    seat = folder / "seats" / item["seats"]["A"]
    key = item["case"]
    limit = source.prior.verified()[key]
    book = {}
    # Verify the projected object identities against the pinned R353 record separately.
    n = source.verified()[key]["requests"]["pods"]["request"]
    need(n <= limit["kept"] and limit["usable"] == list(range(1, limit["kept"] + 1)))
    read = source.prior.s.audit.audit.prior.r.read_numbered
    obs = read(seat / "observed")[n - 1]
    need(
        obs["args"] == {"command": "pods"}
        and obs["sha"] == source.prior.s.audit.audit.log.checksum(obs["data"])
    )
    for line in obs["data"].splitlines():
        pod = parse_object(line)
        name = pod["metadata"]["labels"]["app"]
        need(name in source.inp.NAMES and name not in book)
        need(pod["kind"] == "Pod" and pod["metadata"]["namespace"] == "boutique")
        need(
            pod["status"]["phase"] == "Running"
            and not pod["metadata"].get("deletionTimestamp")
        )
        book[name] = units(pod["spec"]["containers"])
    return book


def reconcile(root, base):
    need(h.digest(source.collect(root)) == source.DIGEST)
    observations = {}
    for f, reader in (
        ("isolated287", source.prior.s.base.audit),
        (source.prior.s.FRESH, source.prior.s.audit),
    ):
        folder = root / f
        for item in reader.receipt(folder):
            key = item["case"]
            need(key not in observations and key not in EXTRA)
            projected, off = project(base, steps(key))
            actual = measured(folder, item)
            need(actual == projected)
            observations[key] = {
                "pods": len(actual),
                "containers": sum(len(v) for v in actual.values()),
                "zero": off,
                "seal": h.digest(actual),
            }
    need(observations.keys() == source.verified().keys())
    return dict(sorted(observations.items()))


def predict(caps, base):
    """Use names and active CPU caps alone. Only drop has access to the old value."""
    server = {k: v["server"] for k, v in sorted(caps.items()) if "server" in v}
    known = all(t is not None for t in server.values())
    every = all(t is not None for v in caps.values() for t in v.values())
    missing = sorted([n, k] for n, v in caps.items() for k, t in v.items() if t is None)
    lowest = min(server.values()) if known and server else None
    pairs = {k: base[k].get("server") for k in server}
    choices = {
        "threshold": sorted(k for k, v in server.items() if v <= CAP)
        if known
        else None,
        "min": sorted(k for k, v in server.items() if v == lowest) if known else None,
        "all_containers": sorted(k for k, v in caps.items() if min(v.values()) <= CAP)
        if every
        else None,
        "drop": sorted(k for k, v in server.items() if v < pairs[k])
        if known and None not in pairs.values()
        else None,
        "empty": [],
    }
    return {
        "signature": h.digest(server),
        "choices": choices,
        "missing": missing,
        "no_server": sorted(set(caps) - set(server)),
        "active": caps,
    }


def assemble(base, checked):
    cases = {}
    for k in [*checked, *EXTRA]:
        caps, zero = project(base, steps(k))
        if k in checked:
            need(checked[k]["seal"] == h.digest(caps))
        cases[k] = {
            "split": "discovery" if k in checked else "validation",
            "zero": zero,
            **predict(caps, base),
        }
    return {
        "receipt": source.DIGEST,
        "threshold": CAP,
        "base": base,
        "verified": checked,
        "cases": cases,
    }


def collect(root):
    base = baseline()
    return assemble(base, reconcile(root, base))


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc["verified"].keys() == source.verified().keys())
    need(h.digest(assemble(baseline(), doc["verified"])) == DIGEST)
    return doc["cases"]
