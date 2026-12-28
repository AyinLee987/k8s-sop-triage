"""Verify the lifetime and delivery of a previous business-container log line."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from scripts.recovery_holmes import replay

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "RECOVERY_LOGS_TRIAL.json"
MODES = {
    "main": ["server", "log-shipper"],
    "single": ["server"],
    "reverse": ["log-shipper", "server"],
}
MARK = "BUSINESS_EXIT_2"
MISSING = 'Error from server (BadRequest): previous terminated container "log-shipper" in pod "receipt-sample" not found'
LINE = re.compile(
    r"\[pod/receipt-sample/(server|log-shipper)\] (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{1,9}Z) (BUSINESS_EXIT_[12]|BUSINESS_RECOVERED|HELPER_RUNNING)"
)


def require(ok):
    if not ok:
        raise ValueError("inconsistent restart capture")


def get(f):
    return json.loads(f.read_text(encoding="utf8"))


def inspect_row(d, ns, uid, mode):
    m = d["metadata"]
    require(
        m["namespace"] == ns
        and m["name"] == "receipt-sample"
        and m["uid"] == uid
        and m["resourceVersion"]
    )
    require(m["labels"]["batch"] == ns and not m.get("deletionTimestamp"))
    require([x["name"] for x in d["spec"]["containers"]] == MODES[mode])
    actual = d["status"]["containerStatuses"]
    require(sorted(x["name"] for x in actual) == sorted(MODES[mode]))
    server = next(x for x in actual if x["name"] == "server")
    require(
        all(
            x["name"] == "server"
            or (x["restartCount"] == 0 and x["ready"] and "running" in x["state"])
            for x in actual
        )
    )
    old = server.get("lastState", {}).get("terminated", {})
    key = old.get("containerID")
    require(key and old["exitCode"] == 17)
    return key, [
        server["restartCount"],
        next(iter(server["state"])),
        server["state"].get("waiting", {}).get("reason"),
        server["ready"],
        old["exitCode"],
    ]


def capture(folder, mode, source):
    meta, owner, ids, end = (
        get(folder / (k + ".json")) for k in ("batch", "owner", "ids", "end")
    )
    require(meta["ns"] == owner["namespace"] and meta["mode"] == mode)
    require(list(ids) == ["receipt-sample"])
    start, stop = owner["start"], end["end"]
    records = {}
    instance = set()
    for phase in end["seen"]:
        require(phase in ("waiting", "recovered") and phase not in records)
        raw = get(folder / (phase + ".json"))
        a, b = raw["before"], raw["after"]
        first, before = inspect_row(a, meta["ns"], ids["receipt-sample"], mode)
        last, after = inspect_row(b, meta["ns"], ids["receipt-sample"], mode)
        instance.update((first, last))
        stable = a["metadata"]["resourceVersion"] == b["metadata"]["resourceVersion"]
        if stable:
            require(first == last and before == after)
        pages = raw["pages"]
        result = replay(source, pages["current"], pages["previous"], start, stop)
        records[phase] = {
            "before": before,
            "after": after,
            "stable": stable,
            "pages": pages,
            "display": result,
        }
    return {
        "mode": mode,
        "client": meta["kubectl"],
        "start": start,
        "end": stop,
        "same_exit": len(instance) == 1,
        "states": end["sequence"],
        "records": records,
    }


def load(root, source):
    require(len({get(root / k / "owner.json")["nsuid"] for k in MODES}) == 3)
    return [capture(root / k, k, source) for k in MODES]


def validate_pages(record, batch):
    pages = record["pages"]
    wanted = {"current", "previous", "split", "business", "history"}
    if batch["mode"] != "single":
        wanted.add("helper")
    require(set(pages) == wanted)
    for k, p in pages.items():
        require(
            set(p)
            == (
                {"code", "out"}
                if k in ("current", "previous")
                else {"code", "out", "err"}
            )
        )
        require(type(p["code"]) is int and p["code"] in (0, 1))
        for channel in ("out", "err"):
            for line in p.get(channel, "").splitlines():
                if line == MISSING:
                    require(p["code"] == 1 and (k == "previous" or channel == "err"))
                    continue
                match = LINE.fullmatch(line)
                require(match and channel == "out")
                container, stamp, body = match.groups()
                require(
                    container in MODES[batch["mode"]]
                    and (container == "log-shipper") == (body == "HELPER_RUNNING")
                )
                require(
                    datetime.fromisoformat(batch["start"])
                    <= datetime.fromisoformat(stamp)
                    <= datetime.fromisoformat(batch["end"])
                )
    dst = record["display"]
    require(dst["status"] in ("success", "no_data", "error"))
    for key in ("current", "previous"):
        p = pages[key]
        require(dst[key] == (p["out"].count(MARK) if p["code"] == 0 else 0))
    require(0 <= dst["shown"] <= dst["current"] + dst["previous"])


def summarize(batches, source=None):
    require([b["mode"] for b in batches] == list(MODES))
    report = {}
    for phase in ("waiting", "recovered"):
        counts = Counter()
        for b in batches:
            counts["planned"] += 1
            row = b["records"].get(phase)
            if not row:
                counts["missing"] += 1
                continue
            validate_pages(row, b)
            p = row["pages"]
            d = row["display"]
            if source:
                require(
                    d
                    == replay(source, p["current"], p["previous"], b["start"], b["end"])
                )
            if not row["stable"]:
                counts["transition"] += 1
                continue
            expected = (
                [1, "waiting", "CrashLoopBackOff", False, 17]
                if phase == "waiting"
                else [2, "running", None, True, 17]
            )
            require(row["before"] == row["after"] == expected)
            counts["stable"] += 1
            direct = p["history"]["code"] == 0 and p["history"]["out"].count(MARK) == 1
            counts["direct"] += direct
            raw = p["previous"]
            marker = direct and p["history"]["out"] in raw["out"]
            counts["found_in_combined"] += marker
            counts["nonzero"] += raw["code"] != 0
            counts["helper_missing"] += MISSING in p.get("helper", {}).get("err", "")
            counts["split_error"] += MISSING in p["split"]["err"]
            counts["split_line"] += direct and p["history"]["out"] in p["split"]["out"]
            counts["kept"] += d["previous"]
            counts["shown"] += d["shown"]
            counts["success"] += d["status"] == "success"
            counts["hidden"] += direct and d["shown"] == 0
            counts["discarded"] += marker and raw["code"] != 0 and d["previous"] == 0
        report[phase] = counts
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--holmes", type=Path)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--emit", type=Path)
    g.add_argument("--source", type=Path)
    args = p.parse_args()
    if args.emit or args.source:
        if not args.holmes:
            p.error("missing verified source for process replay")
        local = load(args.emit or args.source, args.holmes)
        if args.emit:
            summarize(local)
            print(json.dumps(local, sort_keys=True, indent=2))
            return
        require(local == get(LEDGER))
    print(json.dumps(summarize(get(LEDGER), args.holmes), sort_keys=True))


if __name__ == "__main__":
    main()
