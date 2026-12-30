"""R303. Seal one original first notice per pilot before consulting tool archives."""

from __future__ import annotations

from collections import Counter

from scripts import cfs_pilot_visibility as pilots
from scripts import harness_session as h
from triage import drift_first_notice, holmes_io
from triage.redecision import require

DOC = pilots.ROOT / "docs" / "PILOT_FIRST_NOTICE.json"
DIGEST = "6aadd061c9bc74ad678349bf7777b83514fc756bf2452ee09be2df11fe98c114"


def predict(history):
    """Stop consuming messages as soon as an alert or rejection is emitted."""
    prefix = []
    turn = issued = 0
    cursor = drift_first_notice.Cursor()
    pending = set()
    for msg in history:
        prefix.append(msg)
        if msg["role"] == "assistant":
            require(not pending)
            calls = msg.get("tool_calls") or []
            start = issued + 1
            issued += len(calls)
            turn += 1
            pending = {c["id"] for c in calls}
            require(len(pending) == len(calls))
            phase = "draft" if calls else "answer"
        elif msg["role"] == "tool":
            require(msg["tool_call_id"] in pending)
            pending.remove(msg["tool_call_id"])
            if pending:
                continue
            phase = "reply"
        else:
            require(not turn)
            continue
        notice = cursor.review(prefix[:], compacted=False)
        if notice["state"] == "unverified":
            return {"state": "unverified", "turn": turn, "phase": phase}
        if notice["state"] == "first":
            require(
                notice["turn"] == turn and notice["phase"] == phase and notice["items"]
            )
            require(all(start <= row["issued"] <= issued for row in notice["items"]))
            return notice
        require(notice == {"state": "quiet"})
        if phase == "answer":
            return notice
    raise ValueError("incomplete pilot")


def messages(raw):
    require(holmes_io.tool_history_problem(raw) is None)
    history = holmes_io.history(raw)
    require(history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
    require(
        holmes_io.replay_counts_match(
            raw, sum(m["role"] == "assistant" for m in history)
        )
    )
    holmes_io.completed_tools(history)
    return history


def freeze():
    return {
        "manifest": pilots.MANIFEST,
        "notices": {case: predict(messages(raw)) for case, raw in pilots.verified()},
    }


def verified():
    frozen = h.get(DOC)
    require(h.digest(frozen) == DIGEST and frozen["manifest"] == pilots.MANIFEST)
    return frozen["notices"]


if __name__ == "__main__":
    actual = freeze()
    require(actual["notices"] == verified())
    print(Counter(row.get("phase", row["state"]) for row in actual["notices"].values()))
