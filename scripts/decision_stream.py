"""Stateless UTF-8 JSON Lines transport for the local Holmes decision observer."""

from __future__ import annotations

import json

from triage import (
    decision_pair,
    decision_review,
    dispatch_review,
    holmes_io,
    monitor_log_scope,
)


def _review(
    line, *, address_states=False, monitor_scope=False, paired_issues=False, log_selection=False,
    population_scope=False, incident_scope=False, verified_batch=None, verified_step=False,
):
    try:
        messages = holmes_io.parse_json(line.decode("utf8"))
        if verified_step:
            from triage import drift_prompt

            dispatch_review._require(
                type(messages) is dict and messages.keys() == {"messages", "compacted", "phase"}
            )
            step = drift_prompt.verified_step(
                messages["messages"], compacted=messages["compacted"], phase=messages["phase"],
                with_links=verified_step == "with-links", with_checks=verified_step == "with-checks",
            )
            return {"version": 1, "state": "ready", **step}
        if verified_batch is not None:
            from triage import drift_prompt

            dispatch_review._require(type(messages) is dict and messages.keys() == {"messages", "compacted"})
            batch = drift_prompt.verified_batch(
                messages["messages"], compacted=messages["compacted"], with_first=verified_batch == "with-first"
            )
            return {"version": 1, "state": "ready", **batch}
        if type(messages) is list and holmes_io._same_json(messages, messages):
            if incident_scope:
                from triage import incident_scope as incident

                return incident.inspect(messages)
            if population_scope:
                from triage import monitor_population

                return monitor_population.inspect(messages)
            if log_selection:
                from triage import log_selection as observer

                return observer.inspect(messages)
            if paired_issues:
                return decision_pair.inspect(messages)
            if monitor_scope:
                return monitor_log_scope.inspect(messages)
            return decision_review.review(messages, address_states=address_states)
    except dispatch_review._INVALID:
        pass
    return {"version": 1, "state": "invalid"}


def serve(
    source, sink, *, limit, address_states=False, monitor_scope=False, paired_issues=False,
    log_selection=False, population_scope=False, incident_scope=False, verified_batch=None, verified_step=False,
):
    """Bound each wire line, including any terminator. Never wait for the next record to flush."""
    extended = type(verified_step) is str and verified_step in ("with-links", "with-checks")
    step_mode = True if extended else verified_step
    modes = (address_states, monitor_scope, paired_issues, log_selection, population_scope, incident_scope, step_mode)
    if verified_batch is not None and (
        type(verified_batch) is not str or verified_batch not in ("current", "with-first") or any(modes)
    ):
        raise ValueError("incompatible verified batch mode")
    if not all(type(x) is bool for x in modes) or sum(modes) > 1:
        raise ValueError("incompatible prefix formats")
    if type(limit) is not int or limit < 1:
        raise ValueError("invalid byte limit")
    ordinal = 0
    while True:
        line = source.readline(limit + 1)
        if not line:
            return 0
        ordinal += 1
        if len(line) > limit:
            # Drain just this record. A valid-looking suffix must not become
            # a separate investigation or shift the next response number.
            while line and not line.endswith(b"\n"):
                line = source.readline(min(limit, 65536))
            note = {"version": 1, "state": "invalid"}
        else:
            note = _review(
                line, address_states=address_states, monitor_scope=monitor_scope, paired_issues=paired_issues,
                log_selection=log_selection, population_scope=population_scope, incident_scope=incident_scope,
                verified_batch=verified_batch, verified_step=verified_step,
            )
        del line
        packet = json.dumps({"sequence": ordinal, "review": note}, allow_nan=False, separators=(",", ":"))
        sink.write(packet.encode("ascii") + b"\n")
        sink.flush()
        del note, packet
