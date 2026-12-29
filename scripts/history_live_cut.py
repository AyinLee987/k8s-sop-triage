"""Retrospective check of the two visible progress notes on FV08, without regrading."""

import json
import re
from datetime import UTC, datetime, timedelta

from scripts import history_live as t
from scripts import history_live_front as front

require = t.require
NS = 10**9


def window(raw, obs, offset_ns, application):
    start = front.timestamp_ns(obs["since"])
    require(start is not None and type(offset_ns) is int and offset_ns > 0)
    kept = []
    for text in raw.splitlines():
        stamp, sep, line = text.partition(" ")
        at = front.timestamp_ns(stamp)
        require(sep and at is not None)
        if at < start:
            continue
        if application:
            try:
                event = front.parse_object(line)
            except (ValueError, RecursionError):
                continue
            at = front.timestamp_ns(event.get("timestamp"))
        if at is not None and start <= at < start + offset_ns:
            kept.append(line)
    snapshot = front.remediate.observe(
        front._Poll("\n".join(kept)), obs["since"], min_seconds=0, max_seconds=0
    )
    changed = sorted(
        k
        for k, v in snapshot.items()
        if k not in ("seconds", "seconds_basis") and v != obs.get(k)
    )
    return {
        "requests": snapshot["requests"],
        "orders": snapshot["checkout_attempts"],
        "different": changed,
    }


def cut_offset(since, note):
    """Parse this example's explicit UTC tenth-of-second timestamp, not the true poll end."""
    start = datetime.fromisoformat(since).astimezone(UTC)
    (clock,) = re.findall(r"\b([0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]) UTC", note)
    end = datetime.combine(
        start.date(), datetime.strptime(clock, "%H:%M:%S.%f").time(), UTC
    )
    if end < start:
        end += timedelta(days=1)
    delta = end - start
    return (delta.days * 86400 + delta.seconds) * NS + delta.microseconds * 1000


def verify(lab):
    (row,) = [r for r in t.h.get(lab / "roster.json") if r["case"] == "FV08"]
    d = lab / "seats" / row["seats"][t.h.EXECUTOR]
    scene = lab / row["slot"]
    require(t.h.get(d / "cli.json")["timeout"])
    notes = [
        json.loads(line)
        for line in (d / "visible.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    require(
        len(notes) == 3
        and "整秒截取比工单多两条" in notes[1]["note"]
        and "466 个请求" in notes[2]["note"]
    )
    require(notes[1]["time"] < notes[2]["time"])
    obs = t.h.get(scene / "obs.json")
    whole = obs["seconds"] * NS
    offset = cut_offset(obs["since"], notes[2]["note"])
    raw = (scene / "front.txt").read_text(encoding="utf-8")
    values = {}
    for label, i in (("whole", whole), ("reported", offset)):
        cri, application = [window(raw, obs, i, k) for k in (False, True)]
        require(cri == application)
        values[label] = {"offset_ms": i // 10**6, **cri}
    return values
