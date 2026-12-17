"""Stateless UTF-8 JSON Lines transport for the local Holmes decision observer."""

from __future__ import annotations

import json

from triage import decision_review, holmes_io


def _review(line, *, address_states=False):
    try:
        messages = holmes_io.parse_json(line.decode("utf8"))
        if type(messages) is list and holmes_io._same_json(messages, messages):
            return decision_review.review(messages, address_states=address_states)
    except (ValueError, TypeError, RecursionError, OverflowError):
        pass
    return {"version": 1, "state": "invalid"}


def serve(source, sink, *, limit, address_states=False):
    """Bound each wire line, including any terminator. Never wait for the next record to flush."""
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
            note = _review(line, address_states=address_states)
        del line
        packet = json.dumps({"sequence": ordinal, "review": note}, allow_nan=False, separators=(",", ":"))
        sink.write(packet.encode("ascii") + b"\n")
        sink.flush()
        del note, packet
