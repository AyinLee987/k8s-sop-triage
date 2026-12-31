"""R410. Use displayed leaders and frozen choices, then attach the incident labels."""

from math import isfinite

from scripts import change_review_run as repeat
from scripts import queue_score as queue
from scripts import ticket_audit_result as audit
from scripts import ticket_transfer_result as pilot

h, need = queue.h, queue.need
traces = audit.previous.traces
prefix = traces.t.prefix


def sources():
    """The public artifacts supplying rankings, decisions, and reference services."""
    files = (
        prefix,
        traces,
        audit.first.run,
        audit.first,
        audit.previous.run,
        audit.run,
        repeat,
        queue,
        pilot.t,
        pilot.run,
        pilot,
    )
    return {**{m.DOC.name: m.DIGEST for m in files}, queue.s.PAGES.name: queue.s.INPUT}


def _leader(board, services, *, metric=False):
    """Require one mapped top service. A full page of ties may hide other leaders."""
    rows = []
    for row in board:
        if isinstance(row, dict):
            name, value = (
                (row.get("name"), row.get("score"))
                if metric
                else (row.get("service"), row.get("change"))
            )
        else:
            name, value = row[0], row[-1]
        if type(value) not in (float, int) or not isfinite(value):
            return None
        if metric and name:
            name = name.split("_", 1)[0].replace("-db", "")
        rows.append((name, value))
    if not rows:
        return None
    top = [s for s, v in rows if v == rows[0][1]]
    if len(top) == 20 or len(set(top)) != 1 or top[0] not in services:
        return None
    return top[0]


def _blind(a, b, services, metrics, trace, old=None, new=None):
    """No reference label is an input to any choice."""
    need(a and b and a["service"] in services and b["service"] in services)
    need(b["dispatch"] in ("send", "hold"))
    changed = a["service"] != b["service"]

    def pick(p):
        if not changed or p is None:
            return None
        need(p["service"] in services)
        return p["service"]

    return {
        "a": a["service"],
        "b": b["service"],
        "send": b["dispatch"] == "send",
        "T": _leader(trace, services),
        "M": _leader(metrics, services, metric=True),
        "old": pick(old),
        "new": pick(new),
    }


def _extra(pages, decisions):
    return {
        k: _blind(
            pair["first"],
            pair["extra"],
            pages[k]["services"],
            pages[k]["metrics"],
            pages[k]["trace"],
        )
        for k, pair in decisions.items()
        if pair["first"] and pair["extra"]
    }


def _current():
    metrics = prefix.verified()
    observations = traces.verified()
    first = audit.first.run.verified()[0]
    follow = audit.previous.run.verified()[0]
    old = audit.run.verified()[0]
    new = repeat.verified()[0]
    valid = {k for k, d in follow.items() if d["A"] and first[k]}
    need(old.keys() == valid)
    need(
        new.keys()
        == {k for k in valid if first[k]["service"] != follow[k]["A"]["service"]}
    )
    rows = {}
    for k in sorted(valid):
        need(observations[k]["eligible"] and metrics["pages"][k]["eligible"])
        row = _blind(
            first[k],
            follow[k]["A"],
            metrics["services"],
            metrics["pages"][k]["metrics"],
            observations[k]["trace"],
            old[k]["P"],
            new[k]["P"] if k in new else None,
        )
        need(row["T"] == observations[k]["emitter"])
        rows[k] = row
    need(len(rows) == 70 and len(new) == 17)
    return rows


def collect():
    cases = queue.verified()["score"]["cases"]
    rows = {
        "R405": _current(),
        "R329": _extra(queue.s.inputs(), cases),
        "R386": _extra(pilot.t.verified()["pages"], pilot.run.verified()[0]),
    }
    need(len(rows["R329"]) == 90 and len(rows["R386"]) == 12)
    labels = {
        "R405": audit.first.verified()["labels"],
        "R329": cases,
        "R386": pilot.verified()["labels"],
    }
    for batch, items in rows.items():
        for k, row in items.items():
            row["truth"] = labels[batch][k]["service"]
    return rows
