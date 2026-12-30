"""R313. Check pre-injection controls and the untouched held-back operator telemetry."""

from __future__ import annotations

import hashlib
from datetime import datetime

from scripts import probe_candidates as route
from scripts import ticket_probe_audit as audit

h, need = audit.h, audit.need
CASES = ("FL10", "FL05", "FL08", "FV08", "FL07", "FL06")
RUNNER = "677e02bdec437e88a09e5237edebbe90a3c484444efe54270d7d93da142cce3f"
TRANSITION = "f71800c5433ef1af69fc9dcdc2de7a6d23f10dfa0ceb0a0592268450489aeedf"
INTERRUPTION = "73bc2bea16635c62cc4eefcd6ceb71efe2dda3d09fb3022e1eeec739dbcc5e6c"


def interrupted(folder, previous):
    case = folder / "FV08-before-ticket-01"
    data = h.get(folder / "source-transition-02.json")
    need(h.digest(data) == INTERRUPTION and data["case"] == "FV08")
    need(data["prior"] == previous and data["app"] == "paymentservice")
    need(
        {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in case.iterdir()}
        == data["files"]
    )
    lines = (case / "status").read_text(encoding="utf8").splitlines()
    events = [line.split(" ", 1)[1] for line in lines]
    need(
        events[-1] == "failed"
        and "verify_recovered ok" in events
        and "ready" not in events
    )
    times = [
        datetime.fromisoformat(row.split(" ", 1)[0]).timestamp()
        for row in lines
        if row.split(" ", 1)[1] in ("confirmed, waiting 600s", "restoring")
    ]
    need(times == data["window"])
    return audit.restart.check(
        h.get(folder / "source-check-02.json"),
        previous,
        window=times,
        expected=data["current"],
        service=data["app"],
    )


def receipt(folder):
    event = h.get(folder / "source-transition-01.json")
    need(h.digest(event) == TRANSITION and event["app"] == "currencyservice")
    need(h.get(folder / "before.json") == event["prior"])
    audit.restart.check(
        h.get(folder / "source-check-01.json"),
        event["prior"],
        window=event["window"],
        expected=event["current"],
        service=event["app"],
    )
    interrupted(folder, event["current"])
    return audit.sealed_roster(folder, CASES, RUNNER)


def pre_window(raw, uid, first, last):
    a, b = raw["start"], raw["end"]
    need(a["uid"] == b["uid"] == uid and uid)
    need(a["data"]["node"] == b["data"]["node"])
    need(first <= a["start"] <= a["end"] < b["start"] <= b["end"] < last + 1)
    need(b["start"] - a["end"] >= 165)
    rows = audit.probe.compare(a["data"], b["data"])
    need(rows == raw["projection"])
    need({r["service"] for r in rows} == audit.probe.SERVICES)
    return {"interval_s": round(b["start"] - a["end"], 3), "rows": rows}


def choose(view):
    """One flagged service admits a review, never an automatic root cause."""
    return {policy: route.choose(view["rows"], policy) for policy in ("failed", "slow")}


def intake(folder, index):
    row = receipt(folder)[index]
    scene = folder / row["slot"]
    status = (scene / "status").read_text(encoding="utf8").splitlines()

    def stamp(phase):
        (start,) = [s.split(" ", 1)[0] for s in status if s.split(" ", 1)[1] == phase]
        return datetime.fromisoformat(start).timestamp()

    first = stamp("healthy comparison")
    last = stamp("confirmed, waiting 600s")
    need(last >= first + 165 and stamp("collect") >= last + 600)
    uid = h.get(folder / "binding.json")["uid"]
    data = h.get(scene / "baseline.json")
    control = pre_window(data, uid, first, last)
    raw = h.get(scene / "measure.json")
    need(
        raw["start"]["start"] >= last + 450
        and raw["start"]["data"]["node"] == data["end"]["data"]["node"]
    )
    missing = {"adservice"} if row["case"] == "FV08" else set()
    for key in ("start", "end"):
        need(
            {r["service"] for r in raw[key]["data"]["rows"]}
            == audit.probe.SERVICES - missing
        )
    seat = audit.read_seat(folder, row, absent=missing)
    return {
        **seat,
        "baseline": control,
        "absent": sorted(missing),
        "choices": choose(seat["probe"]),
        "before": choose(control),
    }


def release(folder):
    paper = intake(folder, 0)
    return {
        "case": paper["case"],
        "seal": h.digest(paper),
        "offsets": paper["probe"]["offsets"],
    }


def complete(folder):
    need(
        h.get(folder / "closed.json")
        == {
            "recovered": len(CASES),
            "original_ready": 15,
            "temporary_nodes": 0,
            "preflight_restarts": 1,
        }
    )
    need(h.get(folder / "first-audit-ok.json") == release(folder))
    return {k: intake(folder, i) for i, k in enumerate(CASES)}
