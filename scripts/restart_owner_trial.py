"""Compare four single-read restart projections on named two-container fixtures."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from scripts.restart_owner_views import judge

NAME = "NAME:.metadata.name,"
FIRST = "FIRST:.spec.containers[0].name"
DECLARED = "DECLARED:.spec.containers[*].name"
STATUS = "STATUS:.status.containerStatuses[*].name"
COUNTS = "RESTARTS:.status.containerStatuses[*].restartCount"
COLUMNS = {
    "first": NAME + FIRST + ",RESTARTS:.status.containerStatuses[0].restartCount",
    "native": "",
    "named": NAME + f"{DECLARED},{STATUS},{COUNTS}",
    "unnamed": NAME + DECLARED + "," + COUNTS,
}
HELPERS = ("log-shipper", "telemetry")
PODS = tuple("sample-" + str(n) for n in range(1, 5))
LEDGER = Path(__file__).resolve().parents[1] / "docs" / "RESTART_OWNER_TRIAL.json"


def require(ok):
    if not ok:
        raise ValueError("restart experiment archive mismatch")


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def cells(mode, text):
    """Preserve malformed data as missing rather than inheriting another row."""
    rows = {k: [] for k in PODS}
    lines = [line.split() for line in text.splitlines() if line.strip()]
    expected = (
        [col.split(":")[0] for col in COLUMNS[mode].split(",")]
        if mode != "native"
        else ["NAME", "READY", "STATUS", "RESTARTS", "AGE"]
    )
    if not lines or lines[0] != expected:
        return rows
    seen = set()
    for line in lines[1:]:
        pod = line[0]
        if pod not in rows or pod in seen:
            return {key: [] for key in PODS}
        seen.add(pod)
        if mode == "native":
            if line[1:3] == ["2/2", "Running"] and (
                len(line) == 5
                or (
                    len(line) == 7
                    and re.fullmatch(r"\([0-9a-z]+", line[4])
                    and line[5] == "ago)"
                )
            ):
                rows[pod] = [line[3]]
        elif len(line) == len(expected):
            rows[pod] = line[1:]
    return rows


def evidence(before, after, logs, aux):
    stable = True
    for obj in (before, after):
        require(obj["metadata"]["uid"] and obj["metadata"]["resourceVersion"])
        require([x["name"] for x in obj["spec"]["containers"]] == ["server", aux])
        require(
            not obj["spec"].get("initContainers")
            and not obj["spec"].get("ephemeralContainers")
        )
        require(obj["status"]["phase"] == "Running")
    for k in ("uid", "resourceVersion"):
        stable &= before["metadata"][k] == after["metadata"][k]
    st = before["status"]["containerStatuses"]
    stable &= st == after["status"]["containerStatuses"]
    require(len(st) == 2 and {x["name"] for x in st} == {"server", aux})
    require(set(logs) == {"server", aux})
    records = []
    for slot in st:
        name = slot["name"]
        require(slot["ready"] and "running" in slot["state"])
        old = slot.get("lastState", {}).get("terminated")
        current, previous = logs[name]
        require(current == ["received", "RUN " + name])
        require(previous[0] in ("received", "missing", "failure"))
        receipt = (
            previous[0]
            if previous[0] != "received"
            else ("exit" if previous[1] == "EXIT " + name else "unrecognized")
        )
        records.append(
            [name, slot["restartCount"], old.get("exitCode") if old else None, receipt]
        )
    return {"stable": stable, "states": records}


def load_batch(folder, aux):
    meta, owner, ids = (
        load(folder / (key + ".json")) for key in ("batch", "owner", "ids")
    )
    require(meta["aux"] == aux and owner["namespace"] == meta["ns"])
    require(set(ids) == set(PODS) and len(set(ids.values())) == 4)
    before, after, tables, logs = (
        load(folder / (key + ".json")) for key in ("before", "after", "tables", "logs")
    )
    require(set(tables) == set(COLUMNS))
    require(all(set(source) == set(PODS) for source in (before, after, logs)))
    entries = {}
    images = set()
    for pod in PODS:
        for d in (before[pod], after[pod]):
            m = d["metadata"]
            require(
                m["name"] == pod
                and m["namespace"] == meta["ns"]
                and m["uid"] == ids[pod]
            )
            images.update(x["imageID"] for x in d["status"]["containerStatuses"])
        entries[pod] = evidence(before[pod], after[pod], logs[pod], aux)
    require(len(images) == 1)
    for raw in tables.values():
        require(
            len(raw) < 4096
            and all(re.fullmatch(r"[\w\s,./()<>:\-]*", x) for x in raw.splitlines())
        )
    return {"aux": aux, "image": images.pop(), "pods": entries, "tables": tables}


def collect(root):
    return [load_batch(root / k, k) for k in HELPERS]


def summarize(batches):
    require([b["aux"] for b in batches] == list(HELPERS))
    require(len({b["image"] for b in batches}) == 1)
    totals = Counter()
    stats = {mode: Counter() for mode in COLUMNS}
    for batch in batches:
        aux = batch["aux"]
        require(
            set(batch["pods"]) == set(PODS) and set(batch["tables"]) == set(COLUMNS)
        )
        parsed = {}
        for mode, raw in batch["tables"].items():
            parsed[mode] = cells(mode, raw)
            stats[mode]["bytes"] += len(raw.encode())
        plan = [(), ("server",), (aux,), ("server", aux)]
        if aux == "telemetry":
            plan.reverse()
        for name, target in zip(PODS, plan, strict=True):
            totals["planned"] += 1
            d = batch["pods"][name]
            require(type(d["stable"]) is bool)
            statuses = d["states"]
            require(len(statuses) == 2 and {x[0] for x in statuses} == {"server", aux})
            ok = d["stable"]
            for k, n, code, prior in statuses:
                require(
                    type(n) is int and n >= 0 and (code is None or type(code) is int)
                )
                require(prior in ("missing", "failure", "exit", "unrecognized"))
                ok &= (n, code) == ((1, 17) if k in target else (0, None))
                totals[("positive_" if k in target else "zero_") + prior] += 1
            totals["stable"] += d["stable"]
            totals["fixture"] += ok
            totals["reversed"] += statuses[0][0] != "server"
            truth = (bool(target), "server" in target, tuple(sorted(target)))
            for mode, tables in parsed.items():
                row = tables[name]
                answers = judge(mode, row) if ok else (None, None, None)
                for what, out, expected in zip(
                    ("any", "server", "owners"), answers, truth, strict=True
                ):
                    result = (
                        "unknown"
                        if out is None
                        else "correct"
                        if out == expected
                        else "wrong"
                    )
                    stats[mode][what + "_" + result] += 1
                if (
                    mode == "first"
                    and ok
                    and len(row) == 2
                    and row[0] == "server"
                    and re.fullmatch(r"\d+", row[1], re.ASCII)
                ):
                    claim = int(row[1]) > 0
                    totals["naive"] += 1
                    for field, valid in zip(("all", "server"), truth[:2], strict=True):
                        if claim != valid:
                            totals[field + ("_excess" if claim else "_miss")] += 1
    return {"totals": totals, "views": stats}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--emit", type=Path)
    mode.add_argument("--source", type=Path)
    args = p.parse_args()
    if args.emit:
        data = collect(args.emit)
        summarize(data)
        print(json.dumps(data, sort_keys=True, indent=2))
        return
    data = load(LEDGER)
    if args.source:
        require(collect(args.source) == data)
    print(json.dumps(summarize(data), sort_keys=True))


if __name__ == "__main__":
    main()
