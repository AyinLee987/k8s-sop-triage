"""R328. Verify the dedicated operator and on-disk measurements before any fork."""

import hashlib
import re

from experiments.business import rpc_split_fixture as fixture
from scripts import jitter_audit as previous

h, need = previous.h, previous.need
FOLDER = "isolated328"
CASES = tuple(fixture.CASES)
RUNNER = "40465beb24a35b7f211f8c7a650562bcd2138c4ecffa4f819cf236d141cf8b43"
ORIGINAL = "cf6c52853e4fcf5a070c71b2f306d88f5bf15cf8db02accc2af8e1171fee7907"
OPERATOR = "f9bde2907c7e5aa278553d1746ef652c5aa3b8e0e549b044b77afcfd21ec1312"
INTERRUPTION = "9c7baa11d7fcdc8634ff8970cddea3c1ba70e705a35db7142e595a6e7048c9bf"
HISTORY = "282ca4414fed608cd7499f9b6292ab152ee050df5346acb6b97583c85f268a55"
ENTRY = "96a583438f0d0926daa42a106d39f7f760d9dd8609648e33598a979fc962ee0d"
OPERATIONS = (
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
FILES = (
    "control.json",
    "baseline.json",
    "instances.json",
    "measure.json",
    "obs.json",
    "timing.json",
    "containers.json",
    "metric-health.jsonl",
    "ticket.txt",
    "since",
    "until",
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def interruption(folder):
    from scripts import handoff_restart

    event = h.get(folder / "source-transition-01.json")
    pods = h.get(folder / "source-check-01.json")
    need(h.digest(event) == INTERRUPTION and h.digest(pods) == HISTORY)
    need(event["case"] == "H03" and event["app"] == "currencyservice")
    need(h.get(folder / "before.json") == event["prior"])
    window = previous.prev.interruption_window(
        folder / "interrupted-01", event["files"], control=True, instances=True
    )
    need(window == event["window"])
    return handoff_restart.check(
        pods,
        event["prior"],
        window=window,
        expected=event["current"],
        service=event["app"],
    )


def validate(folder):
    import json

    files = {k: sha(folder.parent / (k + "328.py")) for k in OPERATIONS}
    need(h.digest(files) == OPERATOR)
    for name in ("origin", "dispose"):
        files[name] = sha(folder.parent / (name + "328v1.py"))
    need(h.digest(files) == ORIGINAL)
    interruption(folder)
    need(
        h.digest(
            {
                "entry.py": fixture.ENTRY.read_text("utf8"),
                "delays.json": json.dumps(
                    previous.jitter_delays.verified(), separators=(",", ":")
                ),
            }
        )
        == ENTRY
    )
    codes = h.get(folder / "codes.json")
    need(
        h.digest(codes) == RUNNER
        and codes == {p.name: sha(p) for p in folder.glob("*.py")}
    )
    need(h.get(folder / "probe.json")["check"])
    need(
        sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) < 512 * 1024**2
    )
    items = h.get(folder / "roster.json")
    need([r["case"] for r in items] == list(CASES))
    need(len({r["slot"] for r in items}) == len(items))
    for row in items:
        slot = row["slot"]
        need(re.fullmatch(r"x[a-f0-9]{10}", slot) and row["cluster"] == 2)
        need((folder / slot).resolve() == folder / slot)
    return items


def sealed(scene):
    meta = h.get(scene / "complete.json")
    need(meta == {n: sha(scene / n) for n in FILES})
    instances = h.get(scene / "instances.json")
    need(len(instances) == len(set(instances)) == 2)
    need(all(re.fullmatch(r"[a-f0-9]{64}", x) for x in instances))
    events = [
        s.split(" ", 1)[1] for s in (scene / "status").read_text("utf8").splitlines()
    ]
    need(events[-1] == "recovered" and not (scene / "fault.txt").exists())
    order = (
        "preflight passed",
        "healthy comparison",
        "clean_slate ok",
        "settle ok",
        "confirmed, waiting 600s",
        "first probe read",
        "collect",
        "observations paired",
        "ready",
        "restoring",
        "verify_recovered ok",
        "recovered",
    )
    need(tuple(s for s in events if s in order) == order)
    return h.digest(meta)


ticket = previous.s.audit.audit


def resources(text):
    """Retain the CPU columns shown on the ticket. Strip Pod suffixes and relative ages."""
    intro = "以下是本次实时测得的 Pod 汇总指标。"
    need(text.count(intro) == 1)
    rows = [s for s in text.split(intro)[1].splitlines() if s.startswith("|")]
    need(
        [x.strip() for x in rows[0].split("|")[3:6]]
        == ["CPU 用量(m, 窗口)", "CPU 上限(m)", "被限流周期占比(窗口)"]
    )
    result = {}
    for line in rows[2:]:
        cells = [x.strip() for x in line.split("|")]
        need(len(cells) == 12)
        match = re.fullmatch(r"([a-z0-9-]+)-[a-z0-9]{8,10}-[a-z0-9]{5}", cells[1])
        need(match and match[1] not in result)
        need(all(re.fullmatch(r"[0-9.%（）()/ -]+", v) for v in cells[3:6]))
        result[match[1]] = dict(
            zip(("used_m", "limit_m", "throttle"), cells[3:6], strict=True)
        )
    need(set(result) == ticket.probe.SERVICES)
    return dict(sorted(result.items()))


def connection(proof, begin, end):
    need(proof["begin"] == begin and proof["end"] == end and begin < end)
    need(
        proof["initial"] == proof["final"]
        and re.fullmatch("[a-f0-9]{64}", proof["initial"])
    )
    cp = proof["connections"]
    if "missing" in cp:
        return None, {"status": "missing"}
    need(cp["version"] == 4)
    margins = previous.margins(cp, begin, end)
    try:
        checked = previous.meter.diagnostics(cp, begin, end)
    except ValueError:
        return None, {"status": "unverified", "margins": margins}
    return checked["bins"], {"status": checked["type"], "margins": margins}


def business(record, case):
    events = record["events"]
    begin, end = record["begin"], record["end"]
    summary = fixture.activity(
        events, begin, end, case, previous.jitter_delays.verified()
    )
    need(summary == record["modes"])
    observed = fixture.page(events, begin, end)
    need(all(v["n"] == summary["business"]["eligible_n"] for v in observed.values()))
    return summary, observed if summary["eligible"] else None


def panel(raw, probe):
    from copy import deepcopy

    from scripts import probe_success

    rows = deepcopy(probe)
    for r in previous.prev.recovered(raw):
        entry = rows["rows"][r["index"] - 1]
        need(entry["service"] == r["service"] and entry["slow"] is None)
        entry["slow"] = r["counter"]["slow"]
    visible = probe_success.q.panel(rows, "C")
    visible["说明"] += probe_success.NOTE
    return visible


def report(scene, case, uid):
    from datetime import datetime

    digest = sealed(scene)
    lines = (scene / "status").read_text("utf8").splitlines()

    def stamp(label):
        (point,) = [x.split(" ", 1)[0] for x in lines if x.split(" ", 1)[1] == label]
        return datetime.fromisoformat(point).timestamp()

    pre, ready = stamp("healthy comparison"), stamp("confirmed, waiting 600s")
    need(pre + 165 <= stamp("settle ok") <= stamp("confirm ok") <= ready)
    need(
        ready + 600
        <= stamp("collect")
        <= stamp("ready")
        <= stamp("restoring")
        <= stamp("recovered")
    )
    since, until = [(scene / key).read_text().strip() for key in ("since", "until")]
    times = [datetime.fromisoformat(x).timestamp() for x in (since, until)]
    baseline, raw, ctrl, timing, obs = [
        h.get(scene / (k + ".json"))
        for k in ("baseline", "measure", "control", "timing", "obs")
    ]
    need(
        raw["start"]["start"] >= ready + 450
        and raw["start"]["data"]["node"] == baseline["end"]["data"]["node"]
    )
    first = previous.s.audit.pre_window(baseline, uid, pre, ready)
    probe = ticket.verify_pair(raw, uid, *times)
    need(ticket.remediate.reliable_observation(obs))
    ticket.link(obs, since, probe)
    description = ticket.remediate.describe(obs, checkout=True)
    original = (scene / "ticket.txt").read_text("utf8")
    need("监控看到的用户侧情况：" + description in original)
    start, stop = raw["start"]["end"], raw["observed"]
    results = {
        "healthy": connection(ctrl, baseline["start"]["end"], baseline["end"]["start"]),
        "incident": connection(timing, start, stop),
    }
    views = {w: r[0] for w, r in results.items()}
    modes, measure = business(timing, case)
    selected = previous.s.audit.choose(probe)["slow"]
    initial = {
        "工单": description,
        "资源": resources(original),
        "存活检查": panel(raw, probe),
    }
    return {
        "digest": digest,
        "initial": initial,
        "control_s": first["interval_s"],
        "sampling_s": round(stop - start, 3),
        "clocks": {w: r[1] for w, r in results.items()},
        "tcp": views,
        "modes": modes,
        "timing": measure,
        "slow": selected,
        "route": previous.route(selected, views),
    }


def intake(folder, index):
    row = validate(folder)[index]
    return report(
        folder / row["slot"], row["case"], h.get(folder / "binding.json")["uid"]
    )


def release(folder):
    data = intake(folder, 0)
    return {"case": CASES[0], "seal": h.digest(data), "digest": data["digest"]}


def collect(folder, *, closed=True):
    rows = validate(folder)
    need(h.get(folder / "first-audit-ok.json") == release(folder))
    if closed:
        proof = h.get(folder / "closed.json")
        need(
            proof["recovered"] == 4
            and proof["preflight_restarts"] == 1
            and proof["temporary_nodes"] == 0
            and proof["original_ready"] == 15
        )
    instances = [h.get(folder / r["slot"] / "instances.json")[1] for r in rows]
    instances.append(h.get(folder / "interrupted-01" / "instances.json")[1])
    need(len(set(instances)) == len(rows) + 1)
    return {r["case"]: intake(folder, i) for i, r in enumerate(rows)}
