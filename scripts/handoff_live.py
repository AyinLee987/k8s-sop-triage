"""R250. Audit same-author handoffs, live query cutoffs and distinct grading passes."""

from __future__ import annotations

import ast
import hashlib
import json
from collections import Counter
from pathlib import Path

from scripts import handoff_checkpoint as gate
from scripts import handoff_draft_grade as draft
from scripts import handoff_restart as restart
from scripts import log_retry_receipts as r

h, need, grade = r.h, r.need, r.grade
CHECKS = {"cases": draft.CASES, "seed": draft.SEED}
ROSTER = "515e5167af1858c8674e65f7303ac45e3c5162b73dd4a8a64a1a39d73c56f835"
RUNNER = "88e2160950c8690e94f0dc362e19781cd8ceb348b455ec61a957764084b3e1ae"
PROBE = "c351dc43ae20babc40fcae4c31bc20d35e21b050b1f9544d55a1938dd5de2ced"
PROMPT = "335d6d93a0fe4eefb2cea636d883a32993277501ee2236041256513b2700f647"
CLOSED = restart.END


def seal(lab):
    roster = h.get(lab / "roster.json")
    need(h.digest(roster) == ROSTER)
    lock = {
        f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in lab.glob("*.py")
    }
    need(lock == h.get(lab / "codes.json") and h.digest(lock) == RUNNER)
    need(
        (lab / "gate.py").read_text(encoding="utf8")
        == Path(gate.__file__).read_text(encoding="utf8")
    )
    text = (lab / "dispatch.py").read_text(encoding="utf8")
    base = next(
        ast.literal_eval(n.value)
        for n in ast.parse(text).body
        if isinstance(n, ast.Assign)
    )
    need(
        r.live.checksum(base) == r.PROMPT
        and r.live.checksum(base + gate.PROMPT + "\n\n") == PROMPT
    )
    need(h.digest(h.get(lab / "probe.json")) == PROBE)
    return roster


def messages(folder):
    file = folder / "handoffs.jsonl"
    if not file.exists():
        return []
    return [draft.parse_object(s) for s in file.read_text(encoding="utf8").splitlines()]


def handoff(folder, arm):
    need(arm in grade.ARMS)
    opened = float((folder / "opened").read_text())
    stop = (
        float((folder / "end").read_text())
        if (folder / "end").is_file()
        else opened + 720
    )
    need(opened <= stop <= opened + 720)
    logs = messages(folder)
    recorded = []
    previous = 0
    for msg in logs:
        need(previous <= msg["at"] <= msg["sent"] and type(msg["ok"]) is bool)
        previous = msg["sent"]
        if msg["ok"]:
            recorded.append(msg)
    need(not logs or arm != "A")
    success = [e["name"] for e in recorded]
    fields = ("draft", "revisions")
    need(success == list(fields[: len(success)]))
    need(success == [k for k in fields if (folder / (k + ".json")).exists()])

    def body(i, reply):
        event = recorded[i]
        rec = h.get(folder / (fields[i] + ".json"))
        need(rec.keys() == {"time", "items"} and opened <= rec["time"] <= stop)
        need(event["at"] - 1000 <= rec["time"] * 10**9 <= event["sent"] + 1000)
        args = json.dumps({"items": rec["items"]}, ensure_ascii=False, sort_keys=True)
        need(
            event["args"] == r.live.checksum(args)
            and event["result"] == r.live.checksum(reply)
        )
        return rec["items"], round((rec["time"] - opened) * 1000)

    out = {
        "attempts": len(logs),
        "after_cutoff": sum(x["name"] == "inspect" for x in logs),
        "draft_ms": None,
        "review_ms": None,
        "roles": None,
        "changes": None,
    }
    if success:
        items, out["draft_ms"] = body(0, gate.REVIEW[arm])
        gate.validate(items, gate.DRAFT)
        out["roles"] = [v["role"] for v in items]
        need(
            all(
                w["encoded"] <= recorded[0]["at"]
                for w in r.read_numbered(folder / "transport")
            )
        )
        if len(success) > 1:
            patch, out["review_ms"] = body(1, gate.FINISH)
            out["changes"] = gate.changes(items, patch)
    return out


def probes(lab):
    wire, echo = [h.get(lab / (k + ".json")) for k in ("wire", "echo")]
    need(set(wire) == set(echo) == set(draft.ARMS))
    results = {}
    for arm, seat in wire.items():
        folder = lab / "seats" / seat
        need([v["name"] for v in messages(folder)] == ["draft", "inspect", "revisions"])
        # The last marker in synthetic, ticket-free probes has no submission time.
        need(not r.read_numbered(folder) and not r.read_numbered(folder / "transport"))
        need([v["ok"] for v in messages(folder)] == [True, False, True])
        need(messages(folder)[1]["result"] == r.live.checksum("Closed for handoff."))
        e = echo[arm]
        folder = lab / "seats" / e["seat"]
        meta = h.get(folder / "cli.json")
        need(
            meta["model"] == h.EXECUTOR
            and meta["effort"] == "high"
            and not meta["other"]
        )
        need(not meta["queries"] and meta["returncode"] == 0)
        need([v["name"] for v in messages(folder) if v["ok"]] == ["draft", "revisions"])
        need(messages(folder)[0]["result"] == r.live.checksum(gate.REVIEW[arm]))
        need(
            e["echo"]
            and gate.REVIEW[arm][:16] in (folder / "echo").read_text(encoding="utf8")
        )
        changes = gate.changes(
            h.get(folder / "draft.json")["items"],
            h.get(folder / "revisions.json")["items"],
        )
        need(len(changes) == 1 and changes[0][-1] == "remove")
        results[arm] = {"echo": True, "closed": True, "usage": meta["usages"]}
    return results


def card_signal(event):
    if event.get("message") != "request error":
        return None
    if (
        event.get("http.req.method") == "POST"
        and event.get("http.req.path") == "/cart/checkout"
        and r.live.front.card_refusal.reason_matches(event.get("error"))
    ):
        return "refusal"
    return "other"


def refusal(capture, obs, front):
    """Separate a failed order from its latency. Competing errors veto the pair."""
    api = r.live.front
    out = {
        "reported": obs["card_rejected"],
        "legacy": obs["legacy_card_rejected"],
        "observed": None,
    }
    if front["sample"] is None:
        return out
    lines = [line.partition(" ")[2] for line in capture.splitlines()]
    left = front["alignment"]["pre_lines"]
    linked, _, _ = api._links(lines, classify=card_signal)
    cuts, _ = api._cuts(lines[left:], obs)
    need(cuts and len(cuts) == front["alignment"]["cuts"])

    def matches(stop):
        seen = api.remediate._window("\n".join(lines[left : left + stop]))[0]
        need(len(seen) == obs["requests"])
        return {
            row.request_id: row.took_ms
            for row in seen
            if row.status == 500
            and any(
                offset >= left and kind == "refusal"
                for offset, kind in linked.get(row.request_id, ())
            )
        }

    rows = matches(min(cuts))
    need(rows == matches(max(cuts)))
    out.update(observed=len(rows), slow_180ms=sum(ms >= 180 for ms in rows.values()))
    return out


def delivery(wires):
    """Compare command plus delivered bytes, preserving duplicate and failed calls."""
    need(set(wires) == set(grade.ARMS))
    streams = [
        [(tuple(w["command"]), w["sha"], w["error"]) for w in wires[arm]]
        for arm in grade.ARMS
    ]
    a, b, c = map(Counter, streams)
    return {
        "common": sum((a & b & c).values()),
        "equal_bag": a == b == c,
        "equal_order": streams[0] == streams[1] == streams[2],
        "same_number": sum(len(set(v)) == 1 for v in zip(*streams, strict=False)),
    }


def scene_data(lab, row):
    scene = lab / row["slot"]
    info = h.get(scene / "complete.json")
    need(info["case"] == row["case"])
    timing = restart.verify(lab, scene) if row["case"] == "FV08" else r.protocol(scene)
    capture = (scene / "front.txt").read_text(encoding="utf8")
    ticket = grade.live.old.read_ticket(scene)
    views = {}
    wires = {}
    workers = {}
    starts = []
    for arm, seat in row["seats"].items():
        folder = lab / "seats" / seat
        wires[arm] = r.read_numbered(folder / "transport")
        need(
            h.get(folder / "scope.json")
            == {"cfg": "config", "slot": row["slot"], "arm": arm}
        )
        sub = info["pair"][arm]
        need(sub["seat"] == seat)
        result, views[arm], opened = r.from_folder(
            folder,
            "A",
            sub,
            capture,
            ticket,
            expected_prompt=r.PROMPT if arm == "A" else PROMPT,
        )
        starts.append(opened)
        public_claims = handoff(folder, arm)
        meta = h.get(folder / "cli.json")
        need(not any(v[1] == "completed" or v[2] == 0 for v in meta["other"]))
        workers[arm] = {
            **result,
            "handoff": public_claims,
            "issues": len(meta["issues"]),
        }
    common, same = r.shared_reads(views, list(row["seats"]), info)
    skew = max(starts) - min(starts)
    need(round(skew, 2) == info["start_diff"])
    since, until = [(scene / key).read_text().strip() for key in ("since", "until")]
    obs = h.get(scene / "obs.json")
    front = r.live.front.summarize(capture, since, until, obs, allow_inversions=True)
    return {
        **timing,
        "workers": workers,
        "common": common,
        "delivery": delivery(wires),
        "same": same,
        "skew_ms": round(skew * 1000),
        "requests": obs["requests"],
        "frontend": front,
        "refusal": refusal(capture, obs, front),
    }


def trials(lab):
    roster = seal(lab)
    meta = probes(lab)
    data = {row["case"]: scene_data(lab, row) for row in roster}
    grade.intake(lab, **CHECKS)
    need(set(data) == set(draft.CASES))
    return {"probes": meta, "scenes": data}


def size(*dirs):
    return sum(
        p.stat().st_size for folder in dirs for p in folder.rglob("*") if p.is_file()
    )


def results(root, *, run=False):
    lab = root / "isolated250"
    prior = root / "prefix250a"
    after = root / "reports250a"
    records = trials(lab)
    need(h.get(lab / "closed.json") == CLOSED)
    summaries = draft.execute(lab, prior, run=run)
    if run:
        need(not after.exists())
        stage = grade.prepare(lab, **CHECKS)
        need(len(stage.jobs) <= 12 and stage.model == h.EDITOR)
        grade.sessions.execute(stage, after, run=True)
    marks = grade.audit(lab, after, **CHECKS)
    need(size(lab, prior, after) < 512 * 1024**2)
    return {**records, "closed": CLOSED, "draft": summaries, "grades": marks}
