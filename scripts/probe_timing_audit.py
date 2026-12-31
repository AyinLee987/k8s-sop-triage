"""R316. Keep operator timing, earlier live interactions and review inputs separate."""

from __future__ import annotations

import hashlib
from datetime import datetime

from experiments.business import probe_timing_fixture as fx
from experiments.business import probe_timing_observer as meter
from scripts import probe_success as prev

s, h, need = prev.s, prev.h, prev.need
FOLDER = "isolated316"
RUNNER = "9af8d7d3ea2da66b6ec87c04c19b05d5df4c2a423bf0be54c9a477ab6f3035ac"
FIRST_OPERATOR = "60c13501c6f24196db65b8bb1e1a2dc5ea56c3ac2a9de0724470060b0359d056"
SECOND_OPERATOR = "6908fba6ef3486531d8f694bc56d046a01fbe673650df83a261c5f687ea49b77"
OPERATOR = "1a775026091dc05440692eaa9d6d95515dd01237c8ff944c571990b6230ac984"
INTERRUPTION = "cc2b3fed808c405943d3fe85f2419b391b7846b34fbbb4ed7f21d20a23e063da"
HISTORY = "d7060d90fe8db239ccda53c5cb34122eade1e85ecb504270a580c49da75c4be9"
CASES = tuple(fx.CASES)


def interruption_window(scene, files, *, control=False, instances=False):
    need(
        {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in scene.iterdir()}
        == files
    )
    required = {"baseline.json", "fault.txt", "finish", "status"}
    if control:
        required.add("control.json")
    if instances:
        required.add("instances.json")
    need(set(files) == required)
    lines = (scene / "status").read_text(encoding="utf8").splitlines()
    events = [line.split(" ", 1)[1] for line in lines]
    need(not {"ready", "collect", "first probe read"}.intersection(events))
    need(
        events[-5:]
        == [
            "verify_recovered ok",
            "home_latency ok",
            "verify_healthy ok",
            "home_latency ok",
            "failed",
        ]
    )
    error = (scene / "fault.txt").read_text(encoding="utf8")
    need(error.strip().endswith("ValueError: source workload changed"))
    marks = ("confirmed, waiting 600s", "restoring")
    need(tuple(e for e in events if e in marks) == marks)
    times = [
        datetime.fromisoformat(lines[events.index(e)].split(" ", 1)[0]).timestamp()
        for e in marks
    ]
    need(450 <= times[1] - times[0] < 600)
    return times


def interruption(folder):
    from scripts import handoff_restart

    event = h.get(folder / "source-transition-01.json")
    pods = h.get(folder / "source-check-01.json")
    need(h.digest(event) == INTERRUPTION and h.digest(pods) == HISTORY)
    need(event["case"] == "H04" and event["app"] == "paymentservice")
    need(h.get(folder / "before.json") == event["prior"])
    times = interruption_window(folder / "interrupted-01", event["files"])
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
        k: hashlib.sha256((folder.parent / (k + "316.py")).read_bytes()).hexdigest()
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
    for name in ("origin", "dispose"):
        scripts[name] = hashlib.sha256(
            (folder.parent / (name + "316v1.py")).read_bytes()
        ).hexdigest()
    need(h.digest(scripts) == SECOND_OPERATOR)
    interruption(folder)
    saved = (folder.parent / "services316v1.py").read_bytes()
    need(
        h.digest({**scripts, "services": hashlib.sha256(saved).hexdigest()})
        == FIRST_OPERATOR
    )
    need(
        sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()) < 512 * 1024**2
    )
    return s.audit.audit.sealed_roster(folder, CASES, RUNNER)


def check_queries(folder, row):
    """Common entry names may be visible. Neither the switch nor the operator is allowed."""
    seat = folder / "seats" / row["seats"]["A"]
    visible = []
    pages = sorted((seat / "observed").glob("*.json"))
    for i, path in enumerate(pages, 1):
        need(path.name == f"{i:02d}.json")
        page = h.get(path)
        text = page["data"]
        need(hashlib.sha256(text.encode()).hexdigest() == page["sha"])
        visible.append(text)
    merged = "\n".join(visible)
    flags = [
        "net-injector",
        "netem applied",
        "empty initial state",
        "/var/run/timing/until",
        "class Timing(grpc.",
        "method,n,ms,stamp",
        "2600));tmp.rename",
    ]
    return {
        "pages": len(visible),
        "entry_visible": "/opt/measurement/entry.py" in merged,
        "leak": any(v in merged for v in flags),
    }


def coverage(events, start, end, group):
    """Readback is a completion log, so absence after the last observed start is censored."""
    span = {}
    for method in ("business", "health"):
        records = [row for row in events if row[0] == method]
        timer = [row[3] / 1e9 for row in records]
        selected = sorted(row[1] for row in records if start <= row[3] / 1e9 <= end)
        need(selected and min(timer) <= start)
        if group == "app":
            need(selected[-1] - selected[0] + 1 == len(set(selected)) == len(selected))
        span[method] = {
            "post_window": max(timer) > end,
            "last_start_to_cut_ms": round(
                1000 * (end - max(t for t in timer if t <= end))
            ),
        }
    return span


def instrumentation(timing, raw, case):
    first, last = raw["start"]["end"], raw["observed"]
    need(timing["begin"] == first and timing["end"] == last)
    need(timing["initial"] == timing["final"] and len(timing["initial"]) == 64)
    events = timing["events"]
    group = fx.CASES[case]
    need(meter.activity(events, first, last, group) == timing["modes"])
    cp = timing["connections"]
    view = {"modes": timing["modes"], "scope": coverage(events, first, last, group)}
    if "missing" in cp:
        return {**view, "tcp": None, "window": None}
    if cp.get("version") == 2:
        from experiments.business import probe_timing_clocks as clocks

        need(case != CASES[0])
        try:
            diagnostic = clocks.diagnostics(cp, first, last)
        except ValueError:
            return {
                **view,
                "tcp": None,
                "window": None,
                "clock": {"type": "unverified"},
            }
        tcp = diagnostic.pop("tcp")
        return {
            **view,
            "tcp": tcp,
            "window": diagnostic.pop("window"),
            "clock": diagnostic,
        }
    summary = meter.summarize(cp["batch"])
    need(summary == cp["endpoints"])
    a, b = cp["batch"]["start"], cp["batch"]["end"]
    # Operator process bounds must fit exactly inside the observation.
    # Also check workload wall times, allowing for a small clock offset.
    within = (
        first <= cp["before"] <= cp["after"] <= last
        and cp["before"] - 2 <= a < b <= cp["after"] + 2
    )
    return {
        **view,
        "tcp": summary if within else None,
        "window": [round(a - first, 3), round(b - last, 3)],
        "aligned": within,
    }


def recovered(raw):
    result = []
    for i, row in enumerate(raw["projection"], 1):
        if row["status"] != "failed" or row["unknown"] or row["success"] < 4:
            continue
        result.append(
            {"index": i, "service": row["service"], "counter": prev.count(raw, row)}
        )
    return result


def route(selected, tcp):
    if len(selected) != 1 or not tcp or selected[0] not in tcp:
        return None
    item = tcp[selected[0]]
    if item.get("clock_uncertain"):
        return None
    n, k = item["success"], item["slow"]
    if n < 10:
        return None
    side = "path" if 5 * k >= 4 * n else "service" if 5 * k <= n else None
    return [selected[0], side] if side else None


def intake(folder, index):
    row = receipt(folder)[index]
    scene = folder / row["slot"]
    status = (scene / "status").read_text(encoding="utf8").splitlines()

    def stamp(label):
        (ts,) = [x.split(" ", 1)[0] for x in status if x.split(" ", 1)[1] == label]
        return datetime.fromisoformat(ts).timestamp()

    a = stamp("healthy comparison")
    b = stamp("confirmed, waiting 600s")
    need(
        a + 165 <= stamp("settle ok") <= stamp("confirm ok") <= b
        and stamp("collect") >= b + 600
    )
    need(stamp("ready") <= stamp("restoring") <= stamp("recovered"))
    raw = h.get(scene / "measure.json")
    baseline = h.get(scene / "baseline.json")
    timing = h.get(scene / "timing.json")
    need(raw["start"]["start"] >= b + 450)
    need(raw["start"]["data"]["node"] == baseline["end"]["data"]["node"])
    first = s.audit.pre_window(baseline, h.get(folder / "binding.json")["uid"], a, b)
    seat = s.audit.audit.read_seat(folder, row)
    paper = {
        **seat,
        "baseline": first,
        "absent": [],
        "choices": s.audit.choose(seat["probe"]),
        "before": s.audit.choose(first),
    }
    data = instrumentation(timing, raw, row["case"])
    return {
        **paper,
        **data,
        "recovered": recovered(raw),
        "simple": route(paper["choices"]["slow"], data["tcp"]),
        "access": check_queries(folder, row),
        "archive": h.digest([baseline, raw, timing]),
    }


def project(paper):
    return {
        **s.project(paper),
        "clock": paper.get(
            "clock", {"type": "missing" if not paper["tcp"] else "primary"}
        ),
        **{
            k: paper[k]
            for k in (
                "recovered",
                "tcp",
                "modes",
                "scope",
                "window",
                "simple",
                "access",
                "archive",
            )
        },
    }


def release(folder):
    paper = intake(folder, 0)
    need(not paper["access"]["leak"])
    return {
        "case": paper["case"],
        "seal": h.digest(paper),
        "offsets": paper["probe"]["offsets"],
    }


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
