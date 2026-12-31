"""R415. Predict which database needs verification from cadence and missingness alone."""

import csv
import hashlib
import json
import re
import time
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
from fractions import Fraction
from statistics import median
from urllib.request import Request, urlopen

from scripts import metric_streak as m

source, h, need = m.data, m.h, m.need
W = source.WIDTH
DOC = m.DOC.with_name("PARTIAL_SILENCE.json")
DIGEST = "4189097b6946d3bb52a0256ceff6259fd00eb875012dd1fde1213eae36f600d1"
INDEX = "2d1cc805df684e7f76440eadefd9d638fbc5ccee5832f92981b5b2f06097320d"
DAY = [f"2020-05-{n:02}" for n in range(22, 32)]


def path(day, table):
    return (
        "Telecom/telemetry/"
        + day.replace("-", "_")
        + "/metric/metric_"
        + table
        + ".csv"
    )


def inventory(meta):
    need(meta["sha"] == source.REV)
    targets = {path(day, t) for day in DAY for t in ("container", "service")}
    picked = {}
    for row in meta["siblings"]:
        k = row["rfilename"]
        if k in targets:
            dig = row["lfs"]["sha256"] if "lfs" in row else row["blobId"]
            need(k not in picked and 0 < row["size"] <= 16 * 2**20)
            picked[k] = [row["size"], dig]
    picked = dict(sorted(picked.items()))
    need(picked.keys() == targets and h.digest(picked) == INDEX)
    return picked


class Reader:
    def __init__(self):
        self.remaining = 299 * 2**20
        url = (
            "https://huggingface.co/api/datasets/cdreetz/OpenRCA/revision/"
            + source.REV
            + "?blobs=true"
        )
        self.files = inventory(json.loads(self.read(url, 2**20)))

    def read(self, url, limit):
        for attempt in range(3):
            need(limit <= self.remaining)
            self.remaining -= limit
            try:
                req = Request(url, headers={"Accept-Encoding": "identity"})
                with urlopen(req, timeout=60) as response:
                    need(response.status == 200)
                    buf = response.read(limit + 1)
                need(len(buf) <= limit)
                return buf
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
        raise RuntimeError("unreachable")

    def channels(self, day, table):
        name = path(day, table)
        size, digest = self.files[name]
        raw = self.read(source.BASE + name.removeprefix("Telecom/"), size)
        need(len(raw) == size)
        if len(digest) == 40:
            need(hashlib.sha1(f"blob {size}\0".encode() + raw).hexdigest() == digest)
        else:
            need(hashlib.sha256(raw).hexdigest() == digest)
        rows = csv.reader(source.lines([raw]))
        channels, meta = m.series(x for x in rows if x)
        need(
            all(
                re.fullmatch(("db_" if table == "service" else "docker_") + r"\d{3}", a)
                for a in channels
            )
        )
        meta["sha256"] = hashlib.sha256(raw).hexdigest()
        return channels, meta


def schedule(rows):
    need(next(rows) == ["level", "reason", "component", "timestamp", "datetime"])
    stamps = defaultdict(list)
    for _, _, _, stamp, when in rows:
        need(
            datetime.fromtimestamp(int(stamp), source.ZONE).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            == when
        )
        if when[:10] != source.DAY:
            stamps[when[:10]].append(int(stamp) * 1000)
    need(stamps.keys() == set(DAY) and sum(map(len, stamps.values())) == 45)
    windows = {}
    i = 0
    for day in DAY:
        events = sorted(stamps[day])
        need(len(events) == len(set(events)))
        for cut in events:
            i += 1
            windows[f"e{i:02}"] = (day, cut)
        start = (
            int(datetime.fromisoformat(day).replace(tzinfo=source.ZONE).timestamp())
            * 1000
        )
        for j in range(18):
            t = start + (2 * j + 1) * W
            if all(abs(t - c) >= 3 * W for c in events):
                windows[f"u{day[-2:]}{j + 1:02}"] = (day, t)
    return windows


def eligible(ts, cut):
    i = bisect_left(ts, cut - W)
    j = bisect_left(ts, cut)
    if j - i < 5:
        return None
    gaps = [ts[r] - ts[r - 1] for r in range(i + 1, j)]
    typical = median(gaps)
    if typical > 90000 or max(max(gaps), cut - ts[j - 1]) > 2 * typical:
        return None
    return j


def support(observed, cut, duration):
    out = {}
    for name, columns in sorted(observed.items()):
        total = 0
        missing = 0
        for ts, _ in columns:
            j = eligible(ts, cut)
            if j is None:
                continue
            total += 1
            missing += int(j == len(ts) or ts[j] >= cut + duration)
        out[name] = [total, missing]
    return out


def decide(counts):
    rate = {}
    silent = []
    active = []
    for k, (n, gone) in counts.items():
        need(0 <= gone <= n)
        if n:
            rate[k] = Fraction(gone, n)
            if gone == n:
                silent.append(k)
            elif k.startswith("db_"):
                active.append(k)
    best, ties = m.winner(rate)
    ok = len(active) >= 2
    if ties:
        state = "tie"
    elif best in silent:
        state = "whole"
    elif not ok:
        state = "gap"
    elif best is None:
        state = "none"
    elif best not in active:
        state = "other"
    else:
        state = "suggest"
    return best if state == "suggest" else None, {
        "state": state,
        "testable": ok,
        "silent": sorted(silent),
        "active_dbs": len(active),
        "best": best,
        "ties": ties,
        "counts": counts,
    }


def page(day, cut, observed, event):
    modes = {}
    picks = {}
    for mode, duration in (("main", 10), ("early3", 3), ("early5", 5), ("late", 10)):
        if not event and mode == "late":
            picks[mode] = None
            continue
        t = cut + 60000 * (mode == "late")
        picks[mode], modes[mode] = decide(support(observed, t, 60000 * duration))
    old = m.page(observed, cut)
    for key in ("absent", "share"):
        name = old["picks"][key]
        picks[key] = name if name and name.startswith("db_") else None
    picks["fixed"] = "db_003"
    picks["mapped"] = "db_003" if picks["main"] else None
    return {"day": day, "cut": cut, "modes": modes, "picks": picks}


def collect(progress=None):
    windows = schedule(source.Source().rows("events"))
    reader = Reader()
    pages = {}
    meta = {}
    for day in DAY:
        obs = {}
        meta[day] = {}
        for table in ("container", "service"):
            channels, info = reader.channels(day, table)
            meta[day][table] = info
            need(obs.keys().isdisjoint(channels))
            obs.update(channels)
        for k, (d, t) in windows.items():
            if d == day:
                pages[k] = page(day, t, obs, k.startswith("e"))
        if progress:
            progress(day, len(pages), reader.remaining)
    return {
        "revision": source.REV,
        "inventory": INDEX,
        "events": source.FILES["events"][2],
        "meta": meta,
        "pages": pages,
    }


def verified():
    packet = h.get(DOC)
    need(
        h.digest(packet) == DIGEST
        and packet["revision"] == source.REV
        and packet["inventory"] == INDEX
    )
    for p in packet["pages"].values():
        for name, v in p["modes"].items():
            need(decide(v["counts"]) == (p["picks"][name], v))
    return packet


if __name__ == "__main__":
    import sys

    packet = verified()
    if sys.argv[1:] == ["--rebuild"]:
        need(packet == collect(print))
    print(h.digest(packet))
