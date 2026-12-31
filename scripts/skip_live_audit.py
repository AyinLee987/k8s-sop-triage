"""R365. Validate two isolated V4 trials before any rewrite or grading call."""

import hashlib
import re
from datetime import datetime

from scripts import handoff_restart as restarts
from scripts import jitter_audit as old
from scripts import skip_review as skip
from scripts import ticket_probe_archive as archived

h, need = old.h, old.need
CASES = ("FV03", "FV07")
FOLDER = "isolated365"
RUNNER = "58c48d92054836edef853f6ab64b205ed45ceec54c3ad60a883ca6c4b370188c"
OPERATOR = "7465ae928829213a63bee2e88ff103c84916879255ff3699a2fb5440d7d455ca"
EVENT = "43684a39f130c260101feae7940bd94a28f36496661679cd1352d37f3f802efc"


def script_lock(folder):
    seq = [
        "origin",
        "origin365v1",
        "bind",
        "cache",
        "blobs",
        "setup",
        "probe",
        "services",
        "build",
        "dispose",
    ]
    items = {
        n: hashlib.sha256(
            (
                folder.parent / (n + ("" if n.endswith("v1") else "365") + ".py")
            ).read_bytes()
        ).hexdigest()
        for n in seq
    }
    need(h.digest(items) == OPERATOR)
    event = h.get(folder / "source-transition-01.json")
    history = h.get(folder / "source-check-01.json")
    need(h.digest(event) == EVENT and h.digest(history) == event["proof"])
    need(
        h.get(folder / "before.json") == event["prior"]
        and event["service"] == "currencyservice"
    )
    restarts.check(
        history,
        event["prior"],
        window=event["window"],
        expected=event["current"],
        service=event["service"],
    )


def receipt(folder):
    script_lock(folder)
    return old.s.audit.audit.sealed_roster(folder, CASES, RUNNER)


def measurement(proof, a, b):
    need(proof["begin"] == a and proof["end"] == b and a < b)
    need(
        proof["initial"] == proof["final"]
        and re.fullmatch("[a-f0-9]{64}", proof["initial"])
    )
    cp = proof["connections"]
    if "missing" in cp:
        return None, {"type": "missing"}
    need(cp["version"] == 4)
    try:
        margins = old.margins(cp, a, b)
    except ValueError:
        return None, {"type": "unverified", "reason": "entry_timing"}
    try:
        result = old.meter.diagnostics(cp, a, b)
    except ValueError:
        return None, {"type": "unverified", "margins": margins}
    counts = result.pop("bins")
    need(counts.keys() == old.fx.PORTS.keys())
    return counts, {**result, "margins": margins}


def intake(folder, index):
    row = receipt(folder)[index]
    scene = folder / row["slot"]
    lines = (scene / "status").read_text(encoding="utf8").splitlines()

    def stamp(tag):
        (value,) = [v.split(" ", 1)[0] for v in lines if v.split(" ", 1)[1] == tag]
        return datetime.fromisoformat(value).timestamp()

    a, b = stamp("healthy comparison"), stamp("confirmed, waiting 600s")
    need(
        a + 165 <= stamp("settle ok") <= stamp("confirm ok") <= b
        and b + 600 <= stamp("collect")
    )
    need(stamp("ready") <= stamp("restoring") <= stamp("recovered"))
    base, raw, control, timing = [
        h.get(scene / (v + ".json"))
        for v in ("baseline", "measure", "control", "timing")
    ]
    need(
        raw["start"]["start"] >= b + 450
        and raw["start"]["data"]["node"] == base["end"]["data"]["node"]
    )
    first = old.s.audit.pre_window(base, h.get(folder / "binding.json")["uid"], a, b)
    seat = old.s.audit.audit.read_seat(folder, row)
    healthy = measurement(control, base["start"]["end"], base["end"]["start"])
    current = measurement(timing, raw["start"]["end"], raw["observed"])
    evidence = {"healthy": healthy[0], "incident": current[0]}
    choice = old.s.audit.choose(seat["probe"])
    route = old.route(choice["slow"], evidence)
    access, cues = old.evidence(folder, row)
    need(cues["calls"] == seat["observed"]["queries"]["calls"])
    seat_dir = folder / "seats" / row["seats"]["A"]
    view = (
        seat["ticket"]
        + "\n"
        + "\n".join(
            h.get(f)["data"] for f in sorted((seat_dir / "observed").glob("*.json"))
        )
    )
    access["leak"] |= bool(
        re.search(
            r"\bFV0[37]\b|source-transition|second363|isolated365|services365\.py|SKIP_REVIEW|injector-boutique",
            view,
            re.IGNORECASE,
        )
    )
    need(not access["leak"])
    roots = archived.labels(seat["answer"]) if seat["answer"] else None
    direction = (
        (route[0], {"path": "network", "service": "app"}[route[1]]) if route else None
    )
    decision = skip.decide(roots, choice["slow"], direction)
    return {
        **seat,
        "baseline": first,
        "absent": [],
        "choices": choice,
        "before": old.s.audit.choose(first),
        "connections": evidence,
        "clocks": {"healthy": healthy[1], "incident": current[1]},
        "recovered": old.prev.recovered(raw),
        "access": access,
        "cues": cues,
        "archive": h.digest([base, raw, control, timing]),
        "original": roots,
        "decision": decision,
        "eligible": seat["observed"]["passed_to_grader"]
        and None not in evidence.values(),
    }


def project(paper):
    return {
        **old.s.project(paper),
        **{
            k: paper[k]
            for k in (
                "connections",
                "clocks",
                "recovered",
                "access",
                "cues",
                "archive",
                "original",
                "decision",
                "eligible",
            )
        },
    }


def first(folder):
    return {"case": CASES[0], "digest": h.digest(project(intake(folder, 0)))}


def complete(folder):
    need(h.get(folder / "first-audit-ok.json") == first(folder))
    return {k: intake(folder, i) for i, k in enumerate(CASES)}
