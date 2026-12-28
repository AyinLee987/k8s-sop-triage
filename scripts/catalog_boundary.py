"""Compare same-RPC durations. The subtraction is not a network latency measurement."""

from __future__ import annotations

import argparse
import itertools
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "CATALOG_BOUNDARY.json"
MODES = ("baseline", "internal", "relay", "split", "detail", "second")
METHODS = ("Check", "ListProducts", "GetProduct")
IMAGES = {
    "reader": "2f3eae327b743160033cec8662362e2190f9aa9a04a1ace1bd05f19106ed4bd3",
    "server": "c358001d318f6bec85f49119653f19bbc235a0a323e45c936dc74460701fd129",
}
MS = 1_000_000


def require(ok):
    if not ok:
        raise ValueError("unverified catalog trial")


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def private(folder, mode):
    from experiments.business.catalog_boundary_pod import NAME, render

    def get(key):
        return read(folder / (key + ".json"))

    batch = get("batch")
    ns = batch["ns"]
    require(
        batch["mode"] == mode and get("owner")["namespace"] == ns and get("end")["end"]
    )
    _, pod = render(ns, mode)
    uid = get("ids")[NAME]
    expected = pod["spec"]
    identity = {}
    for stage in ("started", "final"):
        snap = get(stage)
        meta = snap["metadata"]
        require(
            uid
            and meta["uid"] == uid
            and meta["name"] == NAME
            and meta["namespace"] == ns
            and meta["labels"]["batch"] == ns
        )
        spec = snap["spec"]
        for key in (
            "securityContext",
            "automountServiceAccountToken",
            "restartPolicy",
            "enableServiceLinks",
            "activeDeadlineSeconds",
        ):
            require(spec[key] == expected[key])
        for real, wanted in zip(
            spec["containers"], expected["containers"], strict=True
        ):
            if "ports" in wanted:
                wanted = {
                    **wanted,
                    "ports": [{"protocol": "TCP", **p} for p in wanted["ports"]],
                }
            require(all(wanted[k] == real[k] for k in wanted))
        states = {v["name"]: v for v in snap["status"]["containerStatuses"]}
        require(
            states.keys() == IMAGES.keys() and "running" in states["server"]["state"]
        )
        for key, state in states.items():
            require(
                state["restartCount"] == 0
                and state["imageID"].endswith("@sha256:" + IMAGES[key])
            )
            ident = state["containerID"]
            require(ident and identity.setdefault(key, ident) == ident)
        require(len(set(identity.values())) == 2)
    require(states["reader"]["state"]["terminated"]["exitCode"] == 0)
    startup = [json.loads(line)["message"] for line in get("server")]
    extra = [v for v in startup if "extra latency" in v]
    delay = {"internal": 205, "split": 102}.get(mode, 0)
    require(
        extra == ([f"extra latency enabled (duration: {delay}ms)"] if delay else [])
    )
    require(
        "starting grpc server at :3550" in startup
        and "successfully parsed product catalog json" in startup
    )
    *rows, tail = map(json.loads, get("reader"))
    require(tail["result"] == "done")
    return uid, {"mode": mode, "rows": rows, **tail}


def collect(source):
    groups = []
    identities = set()
    for mode in MODES:
        path = source / ("baseline-a" if mode == "baseline" else mode)
        uid, group = private(path, mode)
        require(uid not in identities)
        identities.add(uid)
        groups.append(group)
    return {"images": IMAGES, "groups": groups}


def band(ns):
    if type(ns) is not int or ns < 0:
        return "?"
    return "S" if ns <= 40 * MS else "L" if ns >= 80 * MS else "?"


def expected(mode, method):
    if method == "Check":
        return "SS"
    if mode == "detail":
        return "SL" if method == "GetProduct" else "SS"
    return {
        "internal": "LS",
        "relay": "SL",
        "split": "LL",
        "baseline": "SS",
        "second": "SS",
    }[mode]


def verify(group, mode):
    require(set(group) == {"mode", "rows", "tcp", "foreign", "exports", "result"})
    require(group["mode"] == mode and group["result"] == "done")
    require(
        type(group["exports"]) is int
        and group["exports"] > 0
        and type(group["foreign"]) is int
        and group["foreign"] >= 0
    )
    require(
        len(group["tcp"]) == 6 and all(type(t) is int and t > 0 for t in group["tcp"])
    )
    orders = [METHODS, *itertools.permutations(METHODS)]
    sequence = [(i, m) for i, order in enumerate(orders) for m in order]
    require(len(group["rows"]) == len(sequence))
    counts = Counter()
    for idx, (row, (g, m)) in enumerate(zip(group["rows"], sequence, strict=True)):
        require(
            set(row)
            == {"i", "group", "method", "ok", "upstream", "post", "elapsed", "spans"}
        )
        require(
            type(row["i"]) is type(row["group"]) is int
            and (row["i"], row["group"], row["method"]) == (idx, g, m)
        )
        require(row["ok"] is True and type(row["spans"]) is list)
        require(
            all(
                type(row[k]) is int and row[k] >= 0
                for k in ("upstream", "post", "elapsed")
            )
        )
        require(
            row["elapsed"] >= row["upstream"] + row["post"] > 0 and row["upstream"] > 0
        )
        for span in row["spans"]:
            require(set(span) == {"id", "parent", "valid", "duration"})
            require(type(span["id"]) is int and type(span["parent"]) is int)
            require(type(span["valid"]) is bool and type(span["duration"]) is int)
            counts[span["id"]] += 1
    return counts


def paired(row, counts):
    if len(row["spans"]) != 1:
        return None
    span = row["spans"][0]
    if not (
        span["valid"]
        and span["id"] > 0
        and counts[span["id"]] == 1
        and span["parent"] == row["i"]
        and 0 < span["duration"] <= row["elapsed"]
    ):
        return None
    return span["duration"]


def summary(values):
    if not values:
        return None
    return [round(f(values) / MS, 3) for f in (min, median, max)]


def evaluate(data):
    require(data.keys() == {"images", "groups"} and data["images"] == IMAGES)
    require(len(data["groups"]) == len(MODES))
    stats = Counter()
    residuals = []
    views = {}
    for mode, group in zip(MODES, data["groups"], strict=True):
        counts = verify(group, mode)
        stats["foreign"] += group["foreign"]
        tcp = group["tcp"]
        stats["tcp"] += len(tcp)
        stats["tcp_short"] += sum(band(x) == "S" for x in tcp)
        values = defaultdict(list)
        digits = defaultdict(Counter)
        for row in group["rows"]:
            if not row["group"]:
                continue
            m = row["method"]
            total = row["elapsed"]
            values[m].append(total)
            inside = paired(row, counts)
            digits[m][band(total)] += 1
            if m == "Check":
                stats["check"] += 1
                stats["check_short"] += band(total) == "S"
                stats["check_missing"] += inside is None
                continue
            stats["business"] += 1
            stats["over_180"] += total >= 180 * MS
            target = expected(mode, m)
            observe = band(row["upstream"]) + band(row["post"])
            stats["marker_agrees"] += observe == target
            stats["clock_only_agrees"] += (band(total) == "L" and "L" in target) or (
                band(total) == "S" and target == "SS"
            )
            key = "??"
            if inside is None:
                stats["unlinked"] += 1
            else:
                stats["matched"] += 1
                values["inside"].append(inside)
                values["outside"].append(total - inside)
                residuals.append(total - inside - row["post"])
                key = band(inside) + band(total - inside)
            digits["segments"][key] += 1
            if "?" in key:
                stats["undecided"] += 1
            elif key == target:
                stats["correct"] += 1
            else:
                stats["wrong"] += 1
            if "?" not in observe and "?" not in key:
                stats["compared"] += 1
                stats["agreed"] += observe == key
        digits["tcp"] = Counter(map(band, tcp))
        views[mode] = {
            "bands": dict(digits),
            "ms": {k: summary(v) for k, v in {"tcp": tcp, **values}.items()},
        }
    same = all(
        views["internal"]["bands"][k] == views["relay"]["bands"][k]
        for k in ("tcp", *METHODS)
    )
    return {
        "totals": stats,
        "same_histograms": same,
        "residual_minus_relay_ms": summary(residuals),
        "groups": views,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--emit", type=Path)
    args = parser.parse_args()
    if args.emit and not args.source:
        parser.error("specify source for initial capture")
    data = collect(args.source) if args.source else read(LEDGER)
    result = evaluate(data)
    if args.emit:
        with args.emit.open("x", encoding="utf8", newline="\n") as out:
            out.write(
                '{\n  "images": '
                + json.dumps(data["images"], sort_keys=True)
                + ',\n  "groups": [\n'
            )
            for j, group in enumerate(data["groups"]):
                if j:
                    out.write(",\n")
                head = {k: v for k, v in group.items() if k != "rows"}
                out.write(
                    "    " + json.dumps(head, sort_keys=True)[:-1] + ', "rows": [\n'
                )
                out.write(
                    ",\n".join(
                        "      " + json.dumps(row, sort_keys=True)
                        for row in group["rows"]
                    )
                )
                out.write("\n    ]}")
            out.write("\n  ]\n}\n")
        require(data == read(args.emit))
    elif args.source:
        require(data == read(LEDGER))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
