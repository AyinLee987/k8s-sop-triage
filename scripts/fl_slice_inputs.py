"""Freeze FL calls for blinded EndpointSlice review. Never invoke archived expressions."""

import random

from scripts.harness_session import digest, encode, safe
from scripts.p0_step_trial import seal
from scripts.redecision import histories
from triage import endpoint_feedback, endpoint_retry


def sources():
    rows = []
    for case, messages, archive in histories():
        positions = {r["tool_call_id"]: i for i, r in enumerate(archive, 1)}
        sent = {}
        received = set()
        turn = 0
        for msg in messages:
            if msg["role"] == "assistant":
                turn += 1
                for req in msg.get("tool_calls") or []:
                    cid = req["id"]
                    if cid in sent:
                        raise ValueError("nonunique request")
                    sent[cid] = len(sent) + 1, turn, req
            if msg["role"] != "tool":
                continue
            cid = msg["tool_call_id"]
            if cid in received:
                raise ValueError("duplicate receipt")
            received.add(cid)
            issued, asked, request = sent[cid]
            i = positions[cid]
            action = endpoint_retry._request(request, i, asked)
            if not action:
                continue
            raw = archive[i - 1]["result"]["data"]
            if (
                not raw
                or not msg["content"].endswith(raw)
                or endpoint_feedback.KEY in msg["content"]
                or not endpoint_retry._reply(action, msg)
            ):
                raise ValueError("unverified observation")
            public = {"query": action.params, "response": raw}
            safe(encode(public))
            rows.append((case, issued, i, asked, turn + 1, public))
        if (
            len(positions) != len(archive)
            or not sent.keys() == received == positions.keys()
        ):
            raise ValueError("bad invocation map")
    if len(rows) != 31 or len({r[0] for r in rows}) != 23:
        raise ValueError("incomplete FL cohort")
    random.Random(2026122813).shuffle(rows)
    return rows


def freeze(root, *, audit=True):
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    rows = sources()
    key = [[c, j, i, t, v, digest(p)] for c, j, i, t, v, p in rows]
    seal(root / "key.json", key, audit)
    packets = [{"id": n, **r[-1]} for n, r in enumerate(rows, 1)]
    return seal(root / "public.json", packets, audit)
