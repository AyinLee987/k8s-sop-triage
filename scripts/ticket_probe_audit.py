"""R287. Check a single, recovered, unassisted V4 investigation and its measurement window."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

from scripts import handoff_live as prior
from scripts import handoff_restart as restart
from scripts import history_live_receipts as log
from scripts import ticket_probe_window as probe
from triage import remediate

h, need = prior.h, prior.need
CASES = ("FL04", "FL09", "FL02", "FL03", "FL01")
RUNNER = "0dd6be85a98d66496137c1ff1594c633f521aa96e03326a0a9e9eaea35dfec2d"


def receipt(folder):
    event = h.get(folder / "source-transition-01.json")
    need(
        h.digest(event)
        == "8005cbe4ec57541388e248ea1420c12b06248671dc8974d633a68fe8411d1807"
    )
    need(h.get(folder / "before.json") == event["prior"])
    restart.check(
        h.get(folder / "source-check-01.json"),
        event["prior"],
        window=event["window"],
        expected=event["current"],
    )
    return sealed_roster(folder, CASES, RUNNER)


def sealed_roster(folder, cases, runner):
    codes = h.get(folder / "codes.json")
    need(
        h.digest(codes) == runner
        and codes
        == {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.glob("*.py")
        }
    )
    need(
        h.get(folder / "probe.json")["check"]
        and h.get(folder / "echo.json")["verified"]
    )
    roster = h.get(folder / "roster.json")
    need([r["case"] for r in roster] == list(cases))
    for row in roster:
        need(row["cluster"] == 2 and re.fullmatch("x[0-9a-f]{10}", row["slot"]))
        need(
            list(row["seats"]) == ["A"]
            and re.fullmatch("[0-9a-f]{12}", row["seats"]["A"])
        )
    need(
        len({r["seats"]["A"] for r in roster})
        == len({r["slot"] for r in roster})
        == len(cases)
    )
    return roster


def verify_pair(raw, uid, since, until):
    a, b = raw["start"], raw["end"]
    need(a["uid"] == b["uid"] == uid and uid)
    end = raw["observed"]
    need(a["start"] <= a["end"] < end <= b["start"] <= b["end"] < until + 1)
    need(since < end and a["data"]["node"] == b["data"]["node"])
    rows = probe.compare(a["data"], b["data"])
    need(rows and rows == raw["projection"])
    for r in rows:
        need((r["status"] == "ok") == (r["slow"] is not None))
        if r["status"] == "ok":
            need(0 <= r["slow"] <= r["success"] and r["failed"] == r["unknown"] == 0)
    offsets = [
        [round(x[point] - base, 3) for point in ("start", "end")]
        for x, base in ((a, since), (b, end))
    ]
    return {"offsets": offsets, "interval_s": round(end - since, 3), "rows": rows}


def link(obs, since, readings, *, absent=frozenset()):
    """Compare the ticket span and probe span without selecting on latency."""
    need(obs["since"] == since and obs["seconds_basis"] == "since")
    need(type(obs["seconds"]) is int and obs["seconds"] > 0)
    # The user observation rounds wall time before the ticket is rendered.
    need(abs(obs["seconds"] - readings["interval_s"]) <= 1)
    need(absent <= probe.SERVICES)
    need({r["service"] for r in readings["rows"]} == probe.SERVICES - absent)
    need(
        len({(r["service"], r["container"]) for r in readings["rows"]})
        == len(readings["rows"])
    )
    first, last = readings["offsets"]
    need(first[1] < readings["interval_s"] and last[0] >= 0)


def intake(folder, index):
    return read_seat(folder, receipt(folder)[index])


def read_seat(folder, row, *, absent=frozenset()):
    scene = folder / row["slot"]
    status = (scene / "status").read_text().splitlines()
    need(
        status[-1].endswith(" recovered")
        and sum(t.endswith(" ready") for t in status) == 1
    )
    uid = h.get(folder / "binding.json")["uid"]
    since, until = [(scene / n).read_text().strip() for n in ("since", "until")]
    times = [datetime.fromisoformat(t).timestamp() for t in (since, until)]
    readings = verify_pair(h.get(scene / "measure.json"), uid, *times)
    obs = h.get(scene / "obs.json")
    need(remediate.reliable_observation(obs))
    link(obs, since, readings, absent=absent)
    seat = row["seats"]["A"]
    d = folder / "seats" / seat
    need(h.get(d / "scope.json") == {"cfg": "config", "slot": row["slot"], "arm": "A"})
    record = h.get(scene / "complete.json")
    info = record["record"]
    need(record["case"] == row["case"] and info["seat"] == seat)
    args = h.get(d / "cli.json")
    calls, _ = log.check_calls(d)
    need(args["model"] == h.EXECUTOR and args["effort"] == "high")
    need(calls["calls"] == info["queries"] and args["submitted"] == info["submitted"])
    need(not [a for a in args["other"] if a[1] == "completed" or a[2] == 0])
    need(h.get(d / "prompt-lock.json")["sha"] == prior.r.PROMPT)
    begin = (datetime.fromisoformat(until) - timedelta(seconds=1000)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    text = (scene / "ticket.txt").read_text(encoding="utf8")
    need("监控看到的用户侧情况：" + remediate.describe(obs, checkout=True) in text)
    ticket = (
        text
        + f"\n工单用户采样的起点 {since}，跨度见工单。可查询的日志时段 {begin} 至 {until}，UTC。"
    )
    need(log.checksum(ticket) == (d / "ticket.sha").read_text())
    answer = None
    if info["submitted"]:
        need(
            0
            <= float((d / "end").read_text()) - float((d / "opened").read_text())
            <= 720
        )
        f = d / "answer.md"
        need(hashlib.sha256(f.read_bytes()).hexdigest() == (d / "receipt").read_text())
        answer = f.read_text(encoding="utf8")
    h.safe(ticket)
    if answer:
        h.safe(answer)
    return {
        "case": row["case"],
        "ticket": ticket,
        "answer": answer,
        "probe": readings,
        "observed": {
            "queries": calls,
            "elapsed": info["elapsed"],
            "passed_to_grader": bool(answer),
            "timeout": args["timeout"],
            "usage": args["usages"],
        },
    }


def release(folder):
    data = intake(folder, 0)
    need(data["case"] == CASES[0])
    return {
        "case": CASES[0],
        "seal": h.digest(data),
        "offsets": data["probe"]["offsets"],
    }


def complete(folder):
    need(
        h.get(folder / "closed.json")
        == {
            "recovered": 5,
            "original_ready": 15,
            "temporary_nodes": 0,
            "preflight_restarts": 1,
        }
    )
    need(h.get(folder / "first-audit-ok.json") == release(folder))
    return {k: intake(folder, i) for i, k in enumerate(CASES)}
