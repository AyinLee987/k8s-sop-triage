"""Validate the empirical-wait trial, its paired socket measurements and prior tool deliveries."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from experiments.business import jitter_connect as meter
from experiments.business import jitter_fixture as fx
from scripts import cadence_inputs as traces
from scripts import jitter_delays
from scripts import probe_timing_audit as prev

h, need, s = prev.h, prev.need, prev.s
FOLDER = "isolated318"
RUNNER = "155ba97c41488fb94ccd8a2501baa9008f3003cf133d87d571e0756fe84e0028"
ORIGINAL = "ad6797e23f8d322033d1582537b50b2da292233523cd7684e96433e42413e4f2"
LEAD = "53007ffabaf83bfac094598b133297176bce4f6b30c6963e0a7158b95bc1eb32"
OPERATOR = "a5deae72a446f5947f34fb113d86071b162c27827b210dc1d7cb5bb136128b13"
INTERRUPTION = "e93c1c4f02da7061ad429404ae9f6c89c8f743ad0f3126d72e6ad5c2b324d744"
HISTORY = "10858ff1699b6ecc2594db71377272c476479bd5510689a82ff56f78838b92e3"
CASES = tuple(fx.CASES)
WINDOWS = ("healthy", "incident")


def interruption(folder):
    from scripts import handoff_restart

    event = h.get(folder / "source-transition-01.json")
    pods = h.get(folder / "source-check-01.json")
    need(h.digest(event) == INTERRUPTION and h.digest(pods) == HISTORY)
    need(event["case"] == "H02" and event["app"] == "currencyservice")
    need(h.get(folder / "before.json") == event["prior"])
    times = prev.interruption_window(
        folder / "interrupted-01", event["files"], control=True
    )
    need(times == event["window"])
    return handoff_restart.check(
        pods,
        event["prior"],
        window=times,
        expected=event["current"],
        service=event["app"],
    )


def receipt(folder):
    scripts = {
        k: hashlib.sha256((folder.parent / (k + "318.py")).read_bytes()).hexdigest()
        for k in (
            "origin",
            "bind",
            "cache",
            "blobs",
            "setup",
            "services",
            "dispose",
            "probe",
            "build",
        )
    }
    need(h.digest(scripts) == OPERATOR)
    interruption(folder)
    for stem in ("origin", "dispose"):
        scripts[stem] = hashlib.sha256(
            (folder.parent / (stem + "318v1.py")).read_bytes()
        ).hexdigest()
    need(h.digest(scripts) == LEAD)
    original = (folder.parent / "services318v1.py").read_bytes()
    need(
        h.digest({**scripts, "services": hashlib.sha256(original).hexdigest()})
        == ORIGINAL
    )
    need(
        sum(z.stat().st_size for z in folder.rglob("*") if z.is_file()) < 512 * 1024**2
    )
    jitter_delays.verified()
    return s.audit.audit.sealed_roster(folder, CASES, RUNNER)


def margins(cp, begin, end):
    need(0 <= cp["verification_s"] <= cp["lead_s"] and cp["lead_s"] >= 5)
    need(begin <= cp["entry_wall"] <= cp["before"])
    ticks = cp["batch"]["ticks"]
    return {
        k: round(t, 6)
        for k, t in {
            "entry": cp["entry_wall"] - begin,
            "verification": cp["verification_s"],
            "lead": cp["lead_s"],
            "host_left": cp["before"] - begin,
            "host_right": end - cp["after"],
            "guest_left": min(min(v) for v in ticks) / 1e9 - begin,
            "guest_right": end - max(max(v) for v in ticks) / 1e9,
        }.items()
    }


def sample(proof, begin, end, *, case="H01"):
    need(proof["begin"] == begin and proof["end"] == end and begin < end)
    need(proof["initial"] == proof["final"] and len(proof["initial"]) == 64)
    cp = proof["connections"]
    if "missing" in cp:
        return None, {"type": "missing"}
    need(case in CASES and cp["version"] == (3 if case == "H01" else 4))
    details = {} if case == "H01" else {"margins": margins(cp, begin, end)}
    try:
        report = meter.diagnostics(cp, begin, end)
    except ValueError:
        return None, {"type": "unverified", **details}
    return report.pop("bins"), {**report, **details}


def instrument(case, baseline, raw, control, timing):
    start, end = raw["start"]["end"], raw["observed"]
    modes = fx.activity(timing["events"], start, end, case, jitter_delays.verified())
    need(modes == timing["modes"])
    window = prev.coverage(timing["events"], start, end, fx.CASES[case])
    healthy = sample(
        control, baseline["start"]["end"], baseline["end"]["start"], case=case
    )
    incident = sample(timing, start, end, case=case)
    return {
        "modes": modes,
        "scope": window,
        "connections": dict(zip(WINDOWS, (healthy[0], incident[0]), strict=True)),
        "clocks": dict(zip(WINDOWS, (healthy[1], incident[1]), strict=True)),
        "archive": h.digest([baseline, raw, control, timing]),
    }


def route(selected, connections):
    if len(selected) != 1 or selected[0] not in fx.PORTS:
        return None
    if any(connections[key] is None for key in WINDOWS):
        return None
    name = selected[0]
    before, after = [connections[key][name] for key in WINDOWS]
    if before["fast"] < 10:
        return None
    if after["slow"] >= 10:
        return [name, "path"]
    if after["fast"] >= 10:
        return [name, "service"]
    return None


def notes(seat, calls):
    # A complete recorded read says when evidence was available at the bridge.
    # The commentary is time-stamped on receipt by the driver, not at generation.
    path = seat / "visible.jsonl"
    if not path.exists():
        return []
    opened = float((seat / "opened").read_text())
    parsed = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    result = []
    for note in parsed:
        delta = note["time"] - opened
        finished = [
            c["n"]
            for c in calls
            if "digest" in c and c["at"] + c["duration"] + 0.006 < delta
        ]
        result.append(
            {
                "digest": h.digest(note["note"]),
                "at": round(delta, 3),
                "returned": finished,
            }
        )
    return result


def evidence(folder, row):
    scene = folder / row["slot"]
    seat = folder / "seats" / row["seats"]["A"]
    since, until = [
        traces.timestamp_ns((scene / k).read_text().strip()) for k in ("since", "until")
    ]
    need(since is not None and until is not None and since < until)
    obs = h.get(scene / "obs.json")
    calls = [h.get(p) for p in sorted(seat.glob("[0-9][0-9].json"))]
    replies = [h.get(p) for p in sorted((seat / "observed").glob("[0-9][0-9].json"))]
    front = None
    access = prev.check_queries(folder, row)
    additional = (
        "20261231800",
        "/var/run/timing/",
        "jitter_entry.py",
        "probe_timing_entry.py",
        "delays.json",
        "TCP_INFO",
    )
    view = (
        (scene / "ticket.txt").read_text(encoding="utf8")
        + "\n"
        + "\n".join(p["data"] for p in replies)
    )
    access["leak"] |= any(term in view for term in additional)
    for c, r in zip([c for c in calls if "digest" in c], replies, strict=True):
        if not traces.is_front(c["op"]) or set(r["args"]) != {"command"}:
            continue
        text = r["data"]
        need(c["digest"] == r["sha"] == traces.live.checksum(text))
        stamps = [
            traces.timestamp_ns(line.partition(" ")[0]) for line in text.splitlines()
        ]
        if not stamps or None in stamps or not min(stamps) <= since <= max(stamps):
            continue
        items, stats = traces.pairs(text, since, until)
        front = {
            "step": c["n"],
            "digest": r["sha"],
            "stats": stats,
            **traces.compress(items),
        }
        break
    return access, {
        "calls": len(calls),
        "ticket": {p: obs[p + "_ms"] for p in ("p50", "p90", "p99")},
        "failed_steps": [c["n"] for c in calls if "digest" not in c],
        "receipt": h.digest(calls),
        "front": front,
        "notes": notes(seat, calls),
    }


def intake(folder, index):
    row = receipt(folder)[index]
    scene = folder / row["slot"]
    lines = (scene / "status").read_text(encoding="utf8").splitlines()

    def stamp(label):
        (ts,) = [x.split(" ", 1)[0] for x in lines if x.split(" ", 1)[1] == label]
        return datetime.fromisoformat(ts).timestamp()

    a = stamp("healthy comparison")
    b = stamp("confirmed, waiting 600s")
    need(
        a + 165 <= stamp("settle ok") <= stamp("confirm ok") <= b
        and b + 600 <= stamp("collect")
    )
    need(stamp("ready") <= stamp("restoring") <= stamp("recovered"))
    baseline, raw, control, timing = [
        h.get(scene / (n + ".json"))
        for n in ("baseline", "measure", "control", "timing")
    ]
    need(raw["start"]["start"] >= b + 450)
    need(raw["start"]["data"]["node"] == baseline["end"]["data"]["node"])
    first = s.audit.pre_window(baseline, h.get(folder / "binding.json")["uid"], a, b)
    seat = s.audit.audit.read_seat(folder, row)
    choices = s.audit.choose(seat["probe"])
    data = instrument(row["case"], baseline, raw, control, timing)
    access, cues = evidence(folder, row)
    need(cues["calls"] == seat["observed"]["queries"]["calls"])
    return {
        **seat,
        **data,
        "baseline": first,
        "absent": [],
        "choices": choices,
        "before": s.audit.choose(first),
        "recovered": prev.recovered(raw),
        "simple": route(choices["slow"], data["connections"]),
        "access": access,
        "cues": cues,
    }


def project(paper):
    keys = (
        "modes",
        "scope",
        "connections",
        "clocks",
        "archive",
        "simple",
        "access",
        "recovered",
        "cues",
    )
    return {**s.project(paper), **{key: paper[key] for key in keys}}


def release(folder):
    d = intake(folder, 0)
    need(not d["access"]["leak"])
    return {"case": d["case"], "seal": h.digest(d), "offsets": d["probe"]["offsets"]}


def complete(folder):
    need(
        h.get(folder / "closed.json")
        == {
            "recovered": 4,
            "original_ready": 15,
            "temporary_nodes": 0,
            "preflight_restarts": 1,
        }
    )
    need(h.get(folder / "first-audit-ok.json") == release(folder))
    return {k: intake(folder, i) for i, k in enumerate(CASES)}
