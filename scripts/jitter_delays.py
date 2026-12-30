"""R318. Build a fixed application-delay distribution from two prior network trials."""

from __future__ import annotations

from statistics import median

from scripts import cadence_inputs as records
from scripts import cadence_score as cues
from triage.log_time import timestamp_ns

need, h = records.need, records.h
DOC = cues.LOCK.with_name("JITTER_DELAYS.json")
DIGEST = "e02ac9dfc65321442de29057e4fe8e3c6789f4145216ba6bd483ab364e41a8a9"
TRAIN = ("H01", "H04")


def extract(text, start, end, expected):
    need(records.live.checksum(text) == expected["digest"])
    items, stats = records.pairs(text, start, end)
    need(stats == expected["stats"])
    need(all(expected[k] == v for k, v in records.compress(items).items()))
    positions = {p.stop for p in items if p.route == "product"}
    need(len(positions) == expected["routes"]["product"])
    times = []
    for j, _, row in records.logs(text):
        if j in positions:
            need(row["message"] == records.END)
            value = float(row["http.resp.took_ms"])
            need(value.is_integer() and 0 <= value < 2**63)
            times.append(int(value))
    need(len(times) == len(positions))
    return times


def observations(root):
    rows = cues.load_inputs()
    need(rows == records.recover(root))
    a = records.timing.audit
    folder = root / a.FOLDER
    results = {}
    for item in a.receipt(folder):
        k = item["case"]
        if k not in TRAIN:
            continue
        seat = folder / "seats" / item["seats"]["A"]
        scene = folder / item["slot"]
        front = rows[k]["front"]
        (page,) = [
            p["data"]
            for path in sorted((seat / "observed").glob("[0-9][0-9].json"))
            if (p := h.get(path))["sha"] == front["digest"]
        ]
        window = [
            timestamp_ns((scene / n).read_text().strip()) for n in ("since", "until")
        ]
        results[k] = extract(page, *window, front)
    need(set(results) == set(TRAIN))
    return results


def distribution(values):
    need(set(values) == set(TRAIN))
    table = []
    summaries = {}
    for k in TRAIN:
        obs = values[k]
        need(obs and all(type(n) is int and n >= 0 for n in obs))
        adjust = [n - 8 for n in obs]
        summaries[k] = {
            "n": len(obs),
            "median": median(obs),
            "min": min(obs),
            "max": max(obs),
            "clipped_low": sum(x < 1 for x in adjust),
            "clipped_high": sum(x > 900 for x in adjust),
        }
        table.extend(max(1, min(900, x)) for x in adjust)
    return {"source": cues.INPUT, "by_source": summaries, "delays": sorted(table)}


def recover(root):
    return distribution(observations(root))


def verified():
    v = h.get(DOC)
    need(h.digest(v) == DIGEST and v["source"] == cues.INPUT)
    for k in TRAIN:
        need(
            v["by_source"][k]["n"]
            == cues.load_inputs()[k]["front"]["routes"]["product"]
        )
    need(len(v["delays"]) == 487 and sorted(v["delays"]) == v["delays"])
    need(all(type(x) is int and 1 <= x <= 900 for x in v["delays"]))
    return v["delays"]
