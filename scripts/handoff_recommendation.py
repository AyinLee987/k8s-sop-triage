"""R254. Distinguish a frontend recommendation RPC warning from a detail lookup.

A match is a request carrying a warning, not the delay of a particular RPC.
The strict timing check requires integer milliseconds from the same event clock.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from scripts import handoff_live as live
from scripts import history_live_front as front
from scripts import history_live_receipts as receipts
from triage.frontend_events import boutique_row

h, need = live.h, live.need
DOC = live.grade.prior.ROOT / "HANDOFF_RECOMMENDATION.json"
DIGEST = "83bedf156ba4cfdddb220db6e5cb550c5aac4c02cc6e18f84f667e4f691ba414"
START = "request started"
KINDS = (START, front._REC, front._DONE)


def kind(event):
    err = event.get("error")
    if front._signal(event) == "catalog_detail_warning":
        return "detail"
    if type(err) is str and front._RPC.fullmatch(err):
        return "rpc"
    return "unclassified"


def join(rows, pod, *, signal=front._REC):
    need(signal in (front._REC, front._AD, front._ERR))
    kinds = (START, signal, front._DONE)
    by_kind = {k: [(i, v) for i, v in rows if v.get("message") == k] for k in kinds}
    if any(len(v) != 1 for v in by_kind.values()):
        return "cardinality", None
    (a, begin), (b, notice), (c, done) = [by_kind[k][0] for k in kinds]
    if not a < b < c:
        return "order", None
    if any(not boutique_row(v, pod) for _, v in rows):
        return "source", None
    for name in ("http.req.id", "http.req.method", "http.req.path", "session"):
        value = begin.get(name)
        if (
            type(value) is not str
            or not value.strip()
            or value.strip() != value
            or any(v.get(name) != value for v in (notice, done))
        ):
            return "context", None
    if not front._match(notice, done):
        return "warning", None
    times = [front.timestamp_ns(v.get("timestamp")) for v in (begin, notice, done)]
    if None in times or times != sorted(times):
        return "clock", None
    ms = front.remediate._completed(done, done["http.req.id"], done["session"]).took_ms
    delta = times[-1] - times[0] - ms * 10**6
    if ms != int(ms) or not 0 <= delta < 10**6:
        return "duration", round(delta)
    return "ok", None


def count(lines, left, end, pod):
    blocked = set()
    groups = defaultdict(list)
    tallies = Counter()
    missed = Counter()
    warnings = Counter()
    offsets = []
    opaque = 0
    for i, text in enumerate(lines):
        try:
            event = front.parse_object(text)
        except (ValueError, RecursionError):
            blocked.update(front.ambiguous_ids(text, KINDS))
            opaque += int(front._REC in text)
            continue
        ident = event.get("http.req.id")
        valid = type(ident) is str and bool(ident.strip()) and ident.strip() == ident
        if event.get("message") == front._REC:
            warnings[kind(event)] += 1
            if not valid:
                missed["identifier"] += 1
        if valid:
            groups[ident].append((i, event))
    for key, rows in groups.items():
        events = [v for _, v in rows if v.get("message") == front._REC]
        if not events:
            continue
        if key in blocked:
            missed["ambiguous"] += len(events)
            continue
        why, delta = join(rows, pod)
        if why != "ok":
            missed[why] += len(events)
            if delta is not None:
                offsets.append(delta)
            continue
        (warn,) = events
        ((i, done),) = [(i, v) for i, v in rows if v.get("message") == front._DONE]
        period = "before" if i < left else "sample" if i < end else "tail"
        audience = "user" if front._user(done) else "background"
        name = kind(warn)
        prefix = (period, audience, name)
        ms = int(float(done["http.resp.took_ms"]))
        err = str(warn.get("error", ""))
        tallies[prefix + ("requests",)] += 1
        tallies[prefix + ("http_200",)] += int(str(done["http.resp.status"]) == "200")
        tallies[prefix + ("http_5xx",)] += int(
            str(done["http.resp.status"]).startswith("5")
        )
        tallies[prefix + ("slow",)] += int(ms >= 180)
        tallies[prefix + ("page_ms",)] += ms
        tallies[prefix + ("nested_unavailable",)] += int(
            "UNAVAILABLE" in err and "FD Shutdown" in err
        )
    groups_out = {}
    for (p, who, signal, k), n in sorted(tallies.items()):
        groups_out.setdefault(p, {}).setdefault(who, {}).setdefault(signal, {})[k] = n
    need(
        sum(missed.values()) + sum(n for k, n in tallies.items() if k[-1] == "requests")
        == sum(warnings.values())
    )
    return {
        "warnings": dict(warnings),
        "opaque_with_marker": opaque,
        "strict": groups_out,
        "excluded": dict(missed),
        "duration_offsets_ns": sorted(offsets),
    }


def replay(home, row, legacy):
    scene = home / row["slot"]
    capture = (scene / "front.txt").read_text(encoding="utf8")
    obs = h.get(scene / "obs.json")
    names = set()
    for seat in row["seats"].values():
        folder = home / "seats" / seat
        need(receipts.exact_delivery(folder, capture))
        for rec in live.r.read_numbered(folder / "observed"):
            if rec["data"] != capture:
                continue
            cmd = rec["args"]["command"].split()
            need(
                cmd[0] == "logs"
                and cmd[1].startswith("frontend-")
                and cmd[2:] in ([], ["server"])
                and rec["sha"] == receipts.checksum(capture)
            )
            names.add(cmd[1])
    (pod,) = names
    info = legacy["alignment"]
    left = info["pre_lines"]
    lines = [s.partition(" ")[2] for s in capture.splitlines()]
    cuts, _ = front._cuts(lines[left:], obs)
    need(info["cuts"] == len(cuts) > 0 and info["status"] == "matched_prefix")
    multiple = [count(lines, left, left + cut, pod) for cut in cuts]
    need(all(v == multiple[0] for v in multiple))
    return {
        "cuts": len(cuts),
        "receivers": len(row["seats"]),
        "inversions": info["inversions"],
        "opaque_lines": info["opaque_lines"],
        "sample_users": obs["requests"],
        "legacy_before": {
            k: legacy["before"]["signals"][k]["linked"]
            for k in ("catalog_error", "catalog_detail_warning")
        },
        **multiple[0],
    }


def recover(root):
    result = {}
    for run in ("201", "250"):
        home = root / ("isolated" + run)
        (row,) = [v for v in h.get(home / "roster.json") if v["case"] == "FV01"]
        original = (
            receipts.verify(home)["FV01"]
            if run == "201"
            else live.trials(home)["scenes"]["FV01"]
        )
        result[run] = replay(home, row, original["frontend"])
    return result


def check():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    return d


if __name__ == "__main__":
    from argparse import ArgumentParser
    from pathlib import Path

    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    opts = p.parse_args()
    if opts.root:
        need(recover(opts.root.resolve()) == check())
    print(h.encode(check()))
