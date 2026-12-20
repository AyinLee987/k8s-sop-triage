"""Replay identical first handoffs requiring disjoint follow-ups, using only synthetic inputs."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, replace
from pathlib import Path

from scripts import cart_write_repair_delivery as delivery
from scripts import log_delivery_repro as lab
from triage import cart_write_filter, holmes_io, log_preview
from triage.redecision import require

ACTIONS = "FXWL"
SPAN = (500, 1500)
COUNT = 6


def _event(t, *, post=True, code=302, probe=False, escape=False):
    line = json.dumps(
        {
            "at": t,
            "http.req.id": f"r{t}",
            "http.req.method": "POST" if post else "GET",
            "http.req.path": "/cart",
            "message": "request complete",
            "http.resp.status": code if post else 200,
            "http.resp.took_ms": 5,
            "tag": "probe" if probe else "shop",
        },
        separators=(",", ":"),
    )
    return t, line.replace("POST", r"P\u004fST") if escape else line


def inputs(i):
    require(type(i) is int and 0 <= i < COUNT)
    # The first three cases have the same initial response, down to the footer.
    rows = []
    if i < 3:
        base = 610 if i == 0 else 1210
        rows = [
            _event(base, probe=i != 1, code=500 if i != 0 else 302),
            _event(base + 87, probe=i != 1, code=500 if i == 2 else 302),
        ]
        rows.extend(_event(1601 + k, post=i != 2, probe=i == 1) for k in range(120))
    elif i == 3:
        rows = [_event(609 + k, post=False) for k in range(122)]
    elif i == 4:
        rows = [_event(654, code=500)]
    elif i == 5:
        rows = [_event(681, escape=True), _event(1289, code=500)]
        rows.extend(_event(1601 + k, post=False) for k in range(119))
    return lab.stages.Case(
        tuple(rows), include="POST /cart" if i < 4 else "/cart", exclude="probe" if i < 4 else None, limit=1
    )


def modify(original, mask):
    require(type(mask) is int and 0 <= mask < 16)
    case = replace(
        original,
        include=cart_write_filter.COMPLETIONS if mask & 1 else original.include,
        exclude=None if mask & 2 else original.exclude,
        limit=120 if mask & 8 else original.limit,
    )
    return case, (0, 2000) if mask & 4 else SPAN


def targets(rows):
    truth = {}
    for line in rows:
        data = holmes_io.parse_object(line)
        if data["http.req.method"] == "POST" and SPAN[0] <= data["at"] <= SPAN[1]:
            require(data["http.req.path"] == "/cart" and data["message"] == "request complete")
            require(data["http.resp.status"] in (302, 500))
            key = data["http.req.id"]
            require(key not in truth)
            truth[key] = data["http.resp.status"]
    return truth


@dataclass
class Page:
    message: str
    hits: dict
    rows: int


@dataclass
class Job:
    total: int
    pages: dict
    expected: dict
    receipt: dict

    def gathered(self, mask):
        return self.pages[0].hits | self.pages[mask].hits

    def complete(self, mask):
        return self.gathered(mask) == self.expected

    def solutions(self):
        return [mask for mask in self.pages if self.complete(mask)]


def replay(run, i):
    original = inputs(i)
    bank = {t: text for t, text in original.rows}
    require(len(bank) == len(original.rows))
    expected = targets(bank.values())
    pages = {}
    first = None
    for mask in range(16):
        case, (a, b) = modify(original, mask)
        # A no-op is equivalent to keeping the original answer. No second RPC.
        if mask and case == original and (a, b) == SPAN:
            pages[mask] = pages[0]
            continue
        out = run(case, start=a, end=b)
        require(out.note and out.note["current"] == out.note["previous"] == "read")
        message = out.message["content"]
        body, footer = log_preview.split_output(out.call.result.data)
        lines = body.splitlines()
        require(footer and message.endswith(out.call.result.data))
        for line in lines:
            key = holmes_io.parse_object(line)["at"]
            require(bank[key] == line)
        hits = targets(lines)
        require(hits.items() <= expected.items())
        pages[mask] = Page(message, hits, len(lines))
        if mask == 0:
            first = out.note
            require(first["recognized"] == len(expected) and first["visible"] == len(hits))
    job = Job(len(expected), pages, expected, first)
    verify_plans(job)
    return job


def verify_plans(job):
    # Independently score the receipts against the actual texts of all replays.
    bits = {"fields": 1, "clear": 2, "outward": 4, "limit120": 8}
    for name in ("plans", "supplements"):
        winners = [
            k
            for k, p in job.pages.items()
            if (job.complete(k) if name == "supplements" else p.hits == job.expected)
        ]
        minimal = {k for k in winners if k and not any(x != k and x & k == x for x in winners)}
        supplied = job.receipt[name]
        require(len(supplied) == len(minimal))
        for plan in supplied:
            key = sum(bits[flag] for flag in plan["changes"])
            require(key in minimal and plan["shown"] == job.pages[key].rows)
            minimal.remove(key)
            if name == "supplements":
                require(plan["kept_from_first"] == len(job.pages[0].hits.keys() - job.pages[key].hits.keys()))


def build(root):
    run = lab._harness(root, True, cart_completions=True, synthetic_input=delivery.wire)
    return [replay(run, i) for i in range(COUNT)]


def summary(jobs):
    require(len(jobs) == COUNT)
    require(len({(j.pages[0].message, j.total) for j in jobs[:3]}) == 1)
    require([j.solutions() for j in jobs[:3]] == [[11], [13], [15]])
    require(jobs[3].total == 0 and jobs[3].pages[0].message == jobs[0].pages[0].message)
    require(jobs[4].complete(0))
    last = jobs[5]
    require(
        last.receipt["state"] == "insufficient"
        and not any(v.hits == last.expected for v in last.pages.values())
    )
    require(last.complete(5) and not last.complete(0))
    return {
        "disjoint": [j.solutions() for j in jobs[:3]],
        "stop": sum(j.complete(0) for j in jobs),
        "all_edits": sum(j.complete(15) for j in jobs),
        "all_edits_triple": sum(j.complete(15) for j in jobs[:3]),
        "reachable": sum(bool(j.solutions()) for j in jobs),
        "union_only": sum(
            not any(v.hits == j.expected for v in j.pages.values()) and bool(j.solutions()) for j in jobs
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(summary(build(parser.parse_args().source)), sort_keys=True))
