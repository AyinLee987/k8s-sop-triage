"""Compare opening prompts with subsequent checkout alerts in cov1, without calling Holmes."""

import json
import re
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1] / "results/alert_batch/cov1"
CHECKOUT = "BoutiqueCheckoutSlow"
CLUSTER = "sop-lab-3"
CASES = tuple(
    f"F{split}{i:02}" for split, n in (("L", 10), ("V", 8)) for i in range(1, n + 1)
)


def require(condition):
    if not condition:
        raise ValueError("incomplete cov1 record")


def utc(value):
    require(value.endswith("Z"))
    return datetime.fromisoformat(value)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def opening(start, rec):
    require(rec["record_only"] is True and not rec.get("error"))
    require(
        rec["incident"] == start["incident"]
        and rec["cluster"] == CLUSTER
        and rec["namespace"] == "boutique"
    )
    alerts = rec["alerts"]
    names = sorted({a["labels"]["alertname"] for a in alerts})
    keys = [a["fingerprint"] + "@" + a["startsAt"] for a in alerts]
    require(
        names == start["alerts"]
        and sorted(keys) == sorted(start["keys"])
        and len(set(keys)) == len(keys) > 0
    )
    lines = []
    for a in sorted(alerts, key=lambda a: a["startsAt"]):
        title = a["annotations"]["summary"].rstrip("。")
        stamp = utc(a["startsAt"]).strftime("%Y-%m-%d %H:%M:%S")
        require(
            a["labels"]["namespace"] == "boutique"
            and utc(a["startsAt"]) <= utc(start["time"])
        )
        lines.append(
            f"- {a['labels']['alertname']}（{stamp} UTC 开始）：{title}。{a['annotations']['description']}".rstrip()
        )
    prompt = rec["prompt"]
    banner = "告警系统报告：\n" + "\n".join(lines) + "\n监控看到的用户侧情况："
    require(prompt.count(banner) == 1)
    sample = prompt.split(banner)[1].split("\n", 1)[0]
    median = rec["observed"]["checkout_p50_ms"]
    require(
        type(median) is int and median >= 0 and rec["observed"]["checkout_attempts"] > 0
    )
    require(re.findall(r"下单请求耗时中位数 ([0-9]+) 毫秒", sample) == [str(median)])
    return median


def inspect(case, data, journal, lookup):
    require((case, data["cluster"], data["tag"]) == (data["scenario"], CLUSTER, "cov1"))
    require(data["confirmed"] is True and not data["poll_errors"])
    begin, fault, end, stop = (
        utc(data["times"][k]) for k in ("begin", "fault", "hold_end", "end")
    )
    require(begin <= fault < end <= stop)
    events = [e for e in journal if begin <= utc(e["time"]) <= stop]
    require(
        events == data["receiver_events"]
        and events == sorted(events, key=lambda e: utc(e["time"]))
    )
    notes = [
        e
        for e in events
        if fault <= utc(e["time"]) <= end and e["event"] in ("start", "skip")
    ]
    require(notes and notes[0]["event"] == "start")
    start = notes[0]
    ident = start["incident"]
    require(re.fullmatch(r"[0-9]{8}-[0-9]{6}-Boutique[A-Za-z+]+", ident))
    rec = lookup(ident)
    median = opening(start, rec)
    t0, ready = utc(start["time"]), utc(rec["started_at"])
    require(t0 <= ready <= utc(rec["finished_at"]) <= end)

    def offset(date):
        return (date - t0).total_seconds()

    at_start = CHECKOUT in start["alerts"]
    # Only group membership is observed. Do not zip group names with new keys.
    later = (
        next((e for e in notes[1:] if CHECKOUT in e["alerts"]), None)
        if not at_start
        else None
    )
    if later:
        require(utc(later["time"]) > ready)
    am = sorted(
        utc(a["startsAt"])
        for a in data["alertmanager"]
        if a["labels"].get("alertname") == CHECKOUT
        and a["labels"].get("namespace") == "boutique"
        and fault <= utc(a["startsAt"]) <= end
    )
    return {
        "case": case,
        "initial": at_start,
        "median": median,
        "ready": offset(ready),
        "hold": offset(end),
        "am": offset(am[0]) if am else None,
        "delivery": offset(utc(later["time"])) if later else None,
        "kind": later["event"] if later else None,
        "stamp_matches": any(utc(key.split("@", 1)[1]) in am for key in later["keys"])
        if later
        else None,
    }


def collect(folder=BASE):
    receiver = folder / f"receiver-{CLUSTER}"
    rows = []
    try:
        journal = [
            json.loads(line)
            for line in (receiver / "events.jsonl")
            .read_text(encoding="utf8")
            .splitlines()
        ]
    except (OSError, ValueError):
        return [{"case": case, "missing": True} for case in CASES]
    for case in CASES:
        try:
            data = read(folder / f"{case}@{CLUSTER}.json")
            row = inspect(
                case,
                data,
                journal,
                lambda ident: read(receiver / ident / "incident.json"),
            )
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            row = {"case": case, "missing": True}
        rows.append(row)
    return rows


def summarize(rows, limit=None):
    require([r["case"] for r in rows] == list(CASES))
    valid = [r for r in rows if not r.get("missing")]
    a = {r["case"] for r in valid if r["initial"]}
    b = a | {
        r["case"]
        for r in valid
        if r["median"] > 200 and (limit is None or r["ready"] <= limit)
    }
    late = {
        r["case"]
        for r in valid
        if r["delivery"] is not None and (limit is None or r["delivery"] <= limit)
    }
    return {
        "cutoff": limit,
        "n": len(rows),
        "missing": len(rows) - len(valid),
        "A": len(a),
        "B": len(b),
        "C": len(b | late),
        "extra_prompt": sorted(b - a - late),
        "extra_notice": sorted(late - b),
        "boundary": [
            r["case"]
            for r in valid
            if (r["hold"] if limit is None else limit) in (r["ready"], r["delivery"])
        ],
        "shorter": [
            r["case"] for r in valid if limit is not None and r["hold"] < limit
        ],
    }


if __name__ == "__main__":
    rows = collect()
    for row in rows:
        print(json.dumps(row))
    for cut in (300, 476, None):
        print(json.dumps(summarize(rows, cut)))
