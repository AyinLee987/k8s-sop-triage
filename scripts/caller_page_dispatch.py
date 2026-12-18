"""Caller-specific Service checks across one or two pages of a single jq reply."""

from __future__ import annotations

from collections import Counter
from itertools import product

from scripts import cart_slice_dispatch as lab
from triage import (
    cart_service_assist,
    field_evidence,
    holmes_io,
    service_assist,
    service_decision,
)

window = lab.window
backend = window.controls
caller = lab.caller
_require = lab._require
_LAYOUTS = {"single": 0, "first": 2, "second": 1}


def _pages(objects, layout):
    _require(len(objects) == 3 and layout in _LAYOUTS)
    split = _LAYOUTS[layout]
    return [objects[:split], objects[split:]] if split else [objects]


def _check(data, reads, pages, name):
    _require(type(reads) is int and reads == len(pages))
    _require(data["notes"] == [] and not data["stderr"])
    expected = [lab._expected(page, False, True, target=name) for page in pages]
    # This wrapped, conditional projection also reads the missing nested ports.
    for group in expected:
        for row in group:
            for member in row["members"]:
                member["ports"] = None
    _require(holmes_io._same_json(data["results"], expected))
    _require(holmes_io._same_json(data["total_items_processed"], 3))
    _require(holmes_io._same_json(data["matches_found"], reads))


def _case(session, logs, lines, mode, layout):
    caller._log(session, logs, lines)
    messages = session.pool.messages
    route = cart_service_assist.select(messages)
    _require(route.state == "selected" and len(route.witnesses) == 9)
    name = session.name = route.service
    fixture, objects = lab._world(name, mode, 3)
    pages = _pages(objects, layout)

    def invoke(label, params):
        if label == "service":
            return backend._reply(
                session.folder, session.template, name, "services", fixture["services"], params
            )
        fixed = lab._broad(True, True, target=name)
        _require(label == "slice" and holmes_io._same_json(params, backend.queries._compact(fixed)))
        text, reads = backend.paged._capture(session.folder, session.template, fixed, lab._PATH, pages)
        _check(holmes_io.parse_object(text), reads, pages, name)
        return text

    session.pool.send(
        session.api,
        lab._batch(name, True, False),
        lab._batch(name, True, True, target=name),
        session.history,
        invoke,
    )
    _require(len(session.history) == 3)
    (req,) = [r for r in messages[2]["tool_calls"] if r["id"] == "slice"]
    (reply,) = [m for m in messages[3:] if m["tool_call_id"] == "slice"]
    status = field_evidence.caller_ports(req, reply)["state"]
    _require(status in ("complete", "unverified"))
    # Determine the follow-up from the visible history alone, even if the
    # provider returned an apparently complete but unrecognized response.
    view = service_decision.preview(messages, name, budget=1).summary
    first = window.trial._outcome(view)
    selected = view["selected"]
    _require(selected in ([], ["slice"]))
    if selected:
        check = service_assist.run(
            messages, name, budget=1, dispatch_batch=lambda batch: session.send(batch, fixture, ["slice"])
        )
        _require(check.state == "checked" and check.offered == 1)
        view = check.summary
    answer = window.trial._outcome(view)
    truth = window._truth(mode)
    _require(answer == truth and len(session.history) == 3 + len(selected))
    stats = Counter(
        cases=1, calls=len(session.history), api_reads=len(pages) + 1 + len(selected), extra=len(selected)
    )
    stats[status] += 1
    stats["before_" + window._score(first, truth)] += 1
    stats["final_" + window._score(answer, truth)] += 1
    return stats


def reproduce(source, logs_source, jq):
    template = backend.queries._templates(source)["jq"]
    api = backend.coach_dispatch._dispatcher(source)
    drive = window.workers.ordered._compile(source, type(api.structured_type(status="success").status))
    logs = caller.cart.logs_trial.pinned._load(logs_source)
    totals = {key: Counter() for key in _LAYOUTS}
    with backend.table._sandbox(jq, query_tools=True) as folder:
        for case in lab._CASES:
            lines = caller.cart.logs_trial.retained._parse(
                logs, caller.cart._wire(case), caller.cart.pages._POD
            )
            for mode, layout in product(caller._MODES, _LAYOUTS):
                prior = None
                for reverse in (False, True):
                    pool = lab._Pool(drive, reverse=reverse, adopt=True, projections_only=False)
                    pool.target_only = True
                    session = window._Session(api, folder, template, pool, None)
                    stats = _case(session, logs, lines, mode, layout)
                    _require(
                        session.name == caller._EXPECTED[case]
                        and not api.counts.errors
                        and not api.counts.backend_calls
                    )
                    if reverse:
                        _require(stats == prior)
                    else:
                        prior = stats
                        totals[layout].update(stats)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": backend.upstream.SHA,
        "jq_version": backend.endpoint_controls._VERSION,
        "schedules": 2,
        "per_schedule": totals,
    }
