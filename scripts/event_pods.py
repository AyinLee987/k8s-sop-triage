"""R372. Freeze event-only aliases without reading any subsequent action."""

import json

from scripts import pod_absence as prior
from triage.event_pods import Join

h, need = prior.h, prior.need
DOC = prior.DOC.with_name("EVENT_PODS.json")
DIGEST = "e573f3af6475a2d5c4501ade097c3148eb2e8d9753f1a4e0b218363e611f4717"


def earliest(stream):
    join = Join(prior.NAMESPACE)
    for call, wire, reply in stream:
        if reply is None:
            continue
        cmd = wire["command"]
        rows = []
        if cmd in (["pods"], ["events"]):
            if reply["args"] != {"command": cmd[0]} or reply["data"] in (
                "(no rows)",
                "",
            ):
                continue
            rows = [json.loads(line) for line in reply["data"].splitlines()]
        shot = join.feed(call["n"], cmd, rows)
        if shot is not None:
            return shot
    return None


def export(shot):
    if shot is None:
        return None
    return {
        "pods": shot.pods,
        "events": shot.events,
        "items": [
            {
                "id": f"E{i}",
                "listed": p.present,
                "killing": p.killed,
                "identities": p.uids,
                "success_after_table": p.success,
            }
            for i, p in enumerate(shot.names, 1)
        ],
    }


def freeze(root):
    cases = prior.verified()
    data = {}
    for key, stream in prior.archives(root):
        need(h.digest(stream) == cases[key]["receipt"] and key not in data)
        data[key] = export(earliest(stream))
    need(data.keys() == cases.keys())
    return {"source": prior.DIGEST, "pages": data}


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["source"] == prior.DIGEST)
    need(plan["pages"].keys() == prior.verified().keys())
    return plan["pages"]
