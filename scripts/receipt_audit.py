"""R370. Check the private operator and seat bindings before and after dispatch."""

import hashlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from scripts import pod_absence as pods
from scripts import receipt_gate as gate
from scripts import receipt_grade as grade
from scripts import receipt_trace as trace
from scripts import skip_live_audit as previous
from scripts import ticket_probe_audit as history

h, need = grade.h, grade.need
FOLDER = "isolated370"
OPERATOR = "36ead983390a37c087e02bb758f7b27524c113930c77e97c62dfeb95819f7aa9"
RUNNER = "a6a7ef74048b301b5eb8c92e918adc2d429d1a6709771f381031daeecc181655"
CONTROL = "e0e23268abddf684e6164e557beb6f7437c5729eabe1dcc0f50c9adee5e22bfe"
INTERVENTION = "7e6a4a1487309545910ad6f047d7bb71654ea0788885e62558dff61024e6ebf9"
OPS = (
    "origin",
    "bind",
    "cache",
    "blobs",
    "setup",
    "probe",
    "services",
    "build",
    "dispose",
)


def receipt(folder):
    need(folder.name == FOLDER and folder.resolve() == folder)
    ops = {
        n: hashlib.sha256((folder.parent / (n + "370.py")).read_bytes()).hexdigest()
        for n in OPS
    }
    need(h.digest(ops) == OPERATOR)
    codes = h.get(folder / "codes.json")
    need(
        h.digest(codes) == RUNNER
        and codes
        == {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.glob("*.py")
        }
    )
    gate_path = folder / "receipt_gate.py"
    need(
        gate_path.read_text(encoding="utf8")
        == Path(gate.__file__).read_text(encoding="utf8")
    )
    need(
        h.get(folder / "probe.json")["check"]
        and h.get(folder / "echo.json")["verified"]
    )
    roster = h.get(folder / "roster.json")
    need([r["case"] for r in roster] == list(grade.CASES))
    for row in roster:
        need(row["cluster"] == 2 and re.fullmatch(r"x[0-9a-f]{10}", row["slot"]))
        need(tuple(row["seats"]) == grade.ARMS)
        need(all(re.fullmatch("[a-f0-9]{12}", seat) for seat in row["seats"].values()))
    need(len({r["slot"] for r in roster}) == len(roster))
    need(
        len({v for r in roster for v in r["seats"].values()})
        == len(roster) * len(grade.ARMS)
    )
    return roster


def context(folder, row):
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
    need(
        lines[-1].endswith(" recovered")
        and stamp("ready") <= stamp("restoring") <= stamp("recovered")
    )
    baseline, raw, control, timing = [
        h.get(scene / (v + ".json"))
        for v in ("baseline", "measure", "control", "timing")
    ]
    need(
        raw["start"]["start"] >= b + 450
        and raw["start"]["data"]["node"] == baseline["end"]["data"]["node"]
    )
    uid = h.get(folder / "binding.json")["uid"]
    first = previous.old.s.audit.pre_window(baseline, uid, a, b)
    healthy = previous.measurement(
        control, baseline["start"]["end"], baseline["end"]["start"]
    )
    current = previous.measurement(timing, raw["start"]["end"], raw["observed"])
    since, until = [(scene / k).read_text().strip() for k in ("since", "until")]
    readings = history.verify_pair(
        raw, uid, *(datetime.fromisoformat(t).timestamp() for t in (since, until))
    )
    obs = h.get(scene / "obs.json")
    need(history.remediate.reliable_observation(obs))
    history.link(obs, since, readings)
    text = (scene / "ticket.txt").read_text(encoding="utf8")
    need(
        "监控看到的用户侧情况：" + history.remediate.describe(obs, checkout=True)
        in text
    )
    begin = (datetime.fromisoformat(until) - timedelta(seconds=1000)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    ticket = (
        text
        + f"\n工单用户采样的起点 {since}，跨度见工单。可查询的日志时段 {begin} 至 {until}，UTC。"
    )
    h.safe(ticket)
    record = h.get(scene / "complete.json")
    need(
        record["case"] == row["case"] and record["record"].keys() == row["seats"].keys()
    )
    data = {
        "ticket": history.log.checksum(ticket),
        "windows": h.digest([baseline, raw, control, timing]),
        "seconds": [first["interval_s"], readings["interval_s"]],
        "tcp": [healthy[1]["type"], current[1]["type"]],
        "observed": {k: obs[k] for k in ("p50_ms", "p90_ms", "p99_ms")},
    }
    return record["record"], ticket, data, stamp("ready"), stamp("restoring")


def timeline(stream, opened):
    steps = []
    for call, wire, reply in stream:
        action = wire["command"][0]
        state = "ok" if reply is not None else "error"
        if (
            reply is None
            and action == "logs"
            and pods.missing(call, wire["command"][1])
        ):
            state = "missing"
        steps.append(
            [
                round(wire["began"] / 1e9 - opened, 3),
                round(wire["encoded"] / 1e9 - opened, 3),
                action,
                trace.aim(call),
                state,
            ]
        )
    return steps


def unsubmitted(d, opened, finished):
    """A failed registration creates no submission event. Bound calls by CLI exit."""
    need(not (d / "end").exists() and not (d / "receipt").exists())
    numbered = history.prior.r.read_numbered
    counts, _ = history.log.check_calls(d)
    replies = iter(numbered(d / "observed"))
    rows = []
    for call, wire in zip(numbered(d), numbered(d / "transport"), strict=True):
        need(opened <= wire["began"] / 1e9 <= wire["encoded"] / 1e9 <= finished)
        need(wire["command"][0] in history.log.ALLOWED)
        need(
            call["op"] == " ".join(wire["command"])
            and wire["error"] is ("digest" not in call)
        )
        response = None
        if not wire["error"]:
            response = next(replies)
            need(response["args"]["command"].split() == wire["command"])
            need(
                response["sha"] == wire["sha"] == history.log.checksum(response["data"])
            )
        rows.append((call, wire, response))
    need(not next(replies, None))
    return rows, counts


def seat(folder, row, arm, record, ticket, opened_after, closed_before):
    name = row["seats"][arm]
    d = folder / "seats" / name
    need(record["seat"] == name)
    need(h.get(d / "scope.json") == {"cfg": "config", "slot": row["slot"], "arm": arm})
    args = h.get(d / "cli.json")
    need(args["model"] == h.EXECUTOR == "gpt-6.2-sol" and args["effort"] == "high")
    need(not [a for a in args["other"] if a[1] == "completed" or a[2] == 0])
    need(
        h.get(d / "prompt-lock.json")["sha"]
        == (CONTROL if arm == "A" else INTERVENTION)
    )
    need(history.log.checksum(ticket) == (d / "ticket.sha").read_text())
    opened = float((d / "opened").read_text())
    need(
        opened_after
        <= opened
        <= args["started"]
        <= args["finished"]
        <= closed_before + 1
    )
    need(
        args["submitted"] == record["submitted"] and record["tokens"] == args["usages"]
    )
    if not record["submitted"]:
        stream, counts = unsubmitted(d, opened, args["finished"])
    elif record["queries"]:
        stream, counts = pods.read(d)
    else:
        counts, _ = history.log.check_calls(d)
        need(not list((d / "transport").glob("*.json")))
        stream = []
    need(counts["calls"] == record["queries"] <= 32)
    need(counts["failed"] == record["errors"] and counts["logs"] == record["logs"])
    need(all(0 <= call["at"] <= 720 for call, _, _ in stream))
    actual = {"seats": {"A": name}}
    page_audit = previous.old.prev.check_queries(folder, actual)
    visible = "\n".join([ticket, *[r["data"] for _, _, r in stream if r]])
    need(
        not page_audit["leak"]
        and not re.search(
            r"\bFV0[37]\b|source-transition|isolated370|services370\.py|injector-boutique|RECEIPT_GRADE|/var/run/timing/|TCP_INFO|jitter_entry\.py",
            visible,
            re.IGNORECASE,
        )
    )
    path = d / "registrations.jsonl"
    events = (
        [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
        if path.exists()
        else []
    )
    issued = gate.read(d / "issued.json")
    registered = gate.read(d / "registered.json")
    need(not (d / "registering").exists())
    answer = None
    elapsed = round(min(args["finished"] - opened, 720), 2)
    if args["submitted"]:
        end = float((d / "end").read_text())
        need(0 <= end - opened <= 720 and gate.submittable(d))
        need(all(e["encoded"] / 1e9 <= end for e in events))
        elapsed = round(end - opened, 2)
        f = d / "answer.md"
        need(hashlib.sha256(f.read_bytes()).hexdigest() == (d / "receipt").read_text())
        answer = f.read_text(encoding="utf8")
        h.safe(answer)
        need(not issued or issued["receipt"] not in answer)
        need(not registered or registered["permit"] not in answer)
    else:
        need(not (d / "receipt").exists() and not (d / "end").exists())
    need(elapsed == record["elapsed"])
    outcome = trace.summarize(
        arm, stream, events, issued, registered, submitted=args["submitted"]
    )
    if outcome["trigger"]:
        delivery = stream[outcome["trigger"] - 1][1]["encoded"]
        outcome["at_s"] = round(delivery / 1e9 - opened, 3)
        outcome["page_bytes"] = len(stream[outcome["trigger"] - 1][2]["data"].encode())
    return (
        {
            "queries": counts,
            "elapsed": elapsed,
            "usage": args["usages"],
            "timeout": args["timeout"],
            "submitted": args["submitted"],
            "report": h.digest(answer) if answer else None,
            "roots": trace.source.labels(answer) if answer else None,
            "trace": h.digest([stream, events, issued, registered]),
            "steps": timeline(stream, opened),
            "checkpoint": outcome,
        },
        answer,
        opened,
    )


def intake(folder, index):
    row = receipt(folder)[index]
    record, ticket, data, ready, restored = context(folder, row)
    case = row["case"]
    projections = {}
    answers = {}
    opened = []
    for arm in grade.ARMS:
        audit, answer, start = seat(
            folder, row, arm, record[arm], ticket, ready, restored
        )
        projections[arm] = audit
        answers[case, arm] = answer
        opened.append(start)
    data.update(arms=projections, start_spread_s=round(max(opened) - min(opened), 3))
    return data, answers


def first(folder):
    data, _ = intake(folder, 0)
    return {"case": grade.CASES[0], "digest": h.digest(data)}


def recover(root):
    folder = root / FOLDER
    data = {}
    answers = {}
    for i, k in enumerate(grade.CASES):
        data[k], texts = intake(folder, i)
        answers.update(texts)
    need(
        h.get(folder / "first-audit-ok.json")
        == {"case": grade.CASES[0], "digest": h.digest(data[grade.CASES[0]])}
    )
    size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    need(size < 768 * 1024**2)
    task = grade.stage(answers)
    lock = {
        "operator": OPERATOR,
        "runner": RUNNER,
        "cases": data,
        "jobs": task.jobs,
        "seal": h.digest(task.seal()),
    }
    return lock, answers
