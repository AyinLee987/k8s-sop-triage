"""A deterministic frontend log source for the pinned Holmes tool. No kube client."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from scripts import log_window_repro as pinned
from triage.log_preview import split_output
from triage.remediate import CHECKOUT
from triage.request_sample import completions

from .policy import Page, Query, patterns

POD = "frontend-synthetic"
_DISPLAY = re.compile(
    r"Display: Showing (?:all ([0-9,]+) |latest ([0-9,]+) of ([0-9,]+) )"
    r"(?:filtered )?logs(?: \(([0-9,]+) omitted\))?"
)


@dataclass(frozen=True, repr=False)
class Response:
    query: Query
    params: dict
    status: str
    text: str


def _number(text):
    return int((text or "0").replace(",", ""))


def visible(reply: Response):
    body, metadata = split_output(reply.text)
    displays = [line for line in metadata.splitlines() if line.startswith("Display:")]
    if len(displays) != 1 or not (match := _DISPLAY.fullmatch(displays[0])):
        raise ValueError("missing pinned display count")
    shown = _number(match[1] or match[2])
    available = _number(match[1] or match[3])
    if (
        shown != len(body.splitlines())
        or shown + _number(match[4]) != available
        or shown > reply.params["limit"]
        or reply.status != ("success" if shown else "no_data")
    ):
        raise ValueError("inconsistent pinned display")
    slow = [item.path == CHECKOUT for _, item in completions(body, pod=POD) if item and item.ms >= 180]
    return Page(shown, available, slow.count(True), slow.count(False))


def parameters(query, limit):
    include, exclude = patterns(query.scope)
    return {
        "namespace": "boutique",
        "pod_name": POD,
        "start_time": pinned._at(query.left * 1000) if query.anchored else str(query.left - query.right),
        "end_time": pinned._at(query.right * 1000) if query.anchored else None,
        "filter": include,
        "exclude_filter": exclude,
        "limit": limit,
    }


@contextmanager
def source(api, stream, now_s, limit):
    """Use the upstream parser/filter on a frozen log stream and query clock."""
    lines = "\n".join(
        f"[{POD}/server] {pinned._at(ms)} {json.dumps(row, allow_nan=False)}" for ms, row in stream
    )
    now = int(pinned.BASE.timestamp()) + now_s

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now, tz)

    def fetch(_params, previous):
        return api._parse_kubectl_logs(None, "" if previous else lines)

    def query(action):
        params = parameters(action, limit)
        agent = SimpleNamespace(_fetch_kubectl_logs=fetch)
        reply = api.fetch_pod_logs(agent, api.FetchPodLogsParams(**params))
        return Response(action, params, reply.status, reply.data)

    with (
        patch.dict(api.process_timestamps_to_int.__globals__, time=SimpleNamespace(time=lambda: now)),
        patch.dict(api.fetch_pod_logs.__globals__, datetime=Clock),
    ):
        yield query
