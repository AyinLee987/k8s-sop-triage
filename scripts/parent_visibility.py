"""Compare explicit and runtime-derived Pod cgroup identity on trusted single-node pages."""

import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from scripts import cfs_counters as counters
from scripts import paired_cfs as paired
from scripts import pod_metrics as pm

CPU = {pm.THROTTLED, pm.PERIODS}


def canonical(path, uid):
    if not path.startswith("/") or any(
        p in ("", ".", "..") for p in path.split("/")[1:]
    ):
        return False
    if not re.fullmatch("[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", uid):
        return False
    for qos in ("burstable", "besteffort", ""):
        suffix = "-" + qos if qos else ""
        prefix = f"/kubepods.slice/kubepods{suffix}.slice" if qos else "/kubepods.slice"
        leaf = "kubepods" + suffix + "-pod" + uid.replace("-", "_") + ".slice"
        driver = "/kubepods" + ("/" + qos if qos else "") + "/pod" + uid
        if path.endswith((prefix + "/" + leaf, driver)):
            return True
    return False


def _mismatch(paths, uid):
    if len(paths) != 1:
        return "different_parents"
    path = next(iter(paths))
    if not path or path == "/":
        return "no_parent"
    if uid in path.replace("_", "-") or uid.replace("-", "") in path:
        return "uid_other_format"
    if re.search(r"[0-9a-f]{8}(?:[-_][0-9a-f]{4}){3}[-_][0-9a-f]{12}", path):
        return "other_uuid"
    return "no_recognized_uuid"


def _directory(index, pod, flags):
    paths = set()
    for name in pod["containers"]:
        _, sample = paired._read(index, pod["name"], name)
        group = next(iter(sample.members[pm.PERIODS]))[1]
        paths.add(group.rpartition("/")[0])
    flags.add("children_passed")
    if len(paths) != 1 or not canonical(next(iter(paths)), pod["uid"]):
        raise counters._Unmeasured(_mismatch(paths, pod["uid"]))
    return paths.pop()


def _metrics(lines):
    row = pm.Metrics()
    try:
        for metric, labels, num, t in lines:
            if metric in CPU:
                if (
                    Decimal(num) != float(num)
                    or labels.get("cpu")
                    or labels.get("interface")
                ):
                    return None
                row.add(metric, labels, float(num), int(t or 0))
    except (ValueError, OverflowError, InvalidOperation):
        return None
    if not CPU <= row.keys() or not pm._cfs(row):
        return None
    n, t = row[pm.THROTTLED]
    d, u = row[pm.PERIODS]
    if not (0 <= n <= d < 2**53 and 946684800000 <= t == u < 4102444800000):
        return None
    return row


def scan(ns, pods, raw):
    hosts = {p["host"] for p in pods}
    if len(hosts) != 1 or not all(hosts):
        raise ValueError("expected exactly one known host")
    index = paired._index((pods, {next(iter(hosts)): raw}), ns)
    groups = defaultdict(list)
    for line in raw.splitlines():
        if not line.startswith("container_") or not (m := pm.LINE.fullmatch(line)):
            continue
        labels = dict(pm.LABEL.findall(m[2]))
        if labels.get("id"):
            groups[labels["id"]].append((m[1], labels, m[3], m[4]))
    out = {}
    for pod in pods:
        name, uid = pod["name"], pod["uid"]
        state = out[name] = {
            "identity": index[0][name],
            "explicit": None,
            "direct": None,
            "fields": set(),
        }
        if not uid:
            state["fields"].add("stop_no_uid")
            continue
        old = [
            entry
            for path, rows in groups.items()
            if path.rsplit("/", 1)[-1].replace("_", "-")
            in {"pod" + uid, "kubepods-burstable-pod" + uid + ".slice"}
            for entry in rows
            if entry[1].get("namespace") == ns
            and entry[1].get("pod") == name
            and not entry[1].get("container")
        ]
        if old:
            state["fields"].add("explicit_seen")
            state["explicit"] = _metrics(old)
        try:
            path = _directory(index, pod, state["fields"])
        except counters._Unmeasured as exc:
            state["fields"].add("stop_" + str(exc))
            continue
        flags = state["fields"]
        flags.add("child_link")
        items = groups.get(path, [])
        if not items:
            flags.add("stop_parent_absent")
            continue
        flags.add("direct_seen")
        if any(
            lbl.get("container")
            or (lbl.get("pod") or name) != name
            or (lbl.get("namespace") or ns) != ns
            for _, lbl, _, _ in items
        ):
            flags.add("conflict")
            continue
        if sum(canonical(candidate, uid) for candidate in groups) != 1:
            flags.add("ambiguous")
            continue
        kinds = {v[0] for v in items}
        if pm.USAGE in kinds:
            flags.add("usage")
        if "container_spec_cpu_quota" in kinds:
            flags.add("quota")
        if CPU <= kinds:
            flags.add("both_counter_names")
        if any(
            not lbl.get("namespace") or not lbl.get("pod") for _, lbl, _, _ in items
        ):
            flags.add("labels_incomplete")
        state["direct"] = _metrics(items)
        if not state["direct"]:
            flags.add("stop_invalid_pair" if CPU <= kinds else "stop_missing_pair")
    return out


def _valid(a, b, method):
    if a is None or not a[method]:
        return False
    if b is None:
        return True
    if not b[method] or a["identity"] != b["identity"]:
        return False
    try:
        counters._period_counts(a[method], b[method])
    except counters._Unmeasured:
        return False
    return True


def summary(page, last=None):
    flags = Counter(k for state in page.values() for k in state["fields"])
    pairs = Counter()
    for name, state in page.items():
        if last is not None and name not in last:
            pairs["neither"] += 1
            continue
        end = last[name] if last is not None else None
        a, b = (_valid(state, end, k) for k in ("explicit", "direct"))
        pairs[("neither", "direct_only", "explicit_only", "both")[2 * a + b]] += 1
    return {"pods": len(page), "fields": dict(flags), "available": dict(pairs)}
