"""One synthetic quote repair followed by a separately scheduled log request.

Exercise the pinned stream, dispatcher, serializer and safeguard without changing
the later request in response to a refusal. Keep fixture state out of the observer.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from functools import partial
from importlib.metadata import version
from itertools import product
from pathlib import Path
from types import SimpleNamespace as Box
from unittest.mock import patch

from scripts import dispatch_stream_case as case
from scripts import dispatch_stream_retries as retries
from scripts import log_stages_repro as pages
from triage import (
    coach_feedback,
    holmes_io,
    log_correction,
    log_precision,
    turn_replay,
)

loop = case.loop
_require = loop._require


class _Observe(log_correction.LogCorrection):
    """Retain the public notices for assertions in this fixed two-attempt fixture."""

    def __init__(self, *args, adopt, **kwargs):
        super().__init__(*args, policy="quote_log" if adopt else None, **kwargs)
        self.notes = []

    @property
    def source(self):
        return self.adopted["issued"] if self.adopted else None

    def _observe(self, history, message):
        super()._observe(history, message)
        if self.latest and self.adopted:
            self.notes.append(self.latest.get("log_recheck"))


def _requests(params, omit, adopt):
    early = case.mixed._call("early", loop._LOG, params)
    if not adopt:
        fn = early["function"]
        fn["arguments"] = fn["arguments"].replace('"error"', "error")
    later = {k: v for k, v in params.items() if not omit or k != "exclude_filter"}
    late = case.mixed._call("late", loop._LOG, later)
    return [{"role": "assistant", "tool_calls": [r]} for r in (early, late)]


def _page(logs, positive):
    return pages.render(logs, pages.Case(((250, "error" if positive else "ok"),)))


def _arm(ctx, early, late, omit, adopt):
    api = case.mixed.coach_dispatch._dispatcher(ctx.source)
    before, after = _page(ctx.logs, early), _page(ctx.logs, late)
    params = before[0]
    _require(holmes_io._same_json(params, after[0]))
    _require(before[1] == ("success" if early else "no_data"))
    _require(after[1] == ("success" if late else "no_data"))
    reads = []

    def backend(*args):
        raise ValueError("unexpected tool")

    def fetch(params):
        _require(holmes_io._same_json(params.model_dump(), before[0]))
        label = "early" if not reads and adopt else "late"
        _, status, body = before if label == "early" else after
        reads.append(label)
        return api.structured_type(status=status, params=before[0], data=body, return_code=0)

    def verify(row, reply, client):
        label = row["id"]
        if label == "early" and not adopt:
            return coach_feedback.supports_hint(row, reply, client, mode=coach_feedback.ARGUMENT_MODE)
        if label not in reads:
            return retries._refused(row, reply, client)
        result = client["result"]
        _, status, body = before if label == "early" else after
        args = holmes_io.parse_object(row["function"]["arguments"])
        state, visible = turn_replay.visible_body(args, reply, loop._LOG)
        return (
            state == "verified"
            and visible == body == result["data"]
            and result["status"] == status
            and holmes_io._same_json(result["params"], params)
            and client["tool_call_id"] == reply["tool_call_id"] == label
            and client["tool_name"] == reply["name"] == loop._LOG
        )

    logging = api.invoke.__self__.tool_executor.get_tool_by_name(loop._LOG)
    with patch.object(logging._toolset, "fetch_pod_logs", fetch):
        env, records = case.run(
            ctx.program,
            ctx.count,
            "all" if adopt else "observe",
            api,
            backend,
            _requests(params, omit, False),
            _requests(params, omit, adopt),
            reverse=False,
            verify_receipt=verify,
            selector=partial(_Observe, adopt=adopt),
        )
    _require(api.counts.errors == api.counts.warnings == int(not adopt) and not api.counts.backend_calls)
    blocked = "late" not in reads
    _require(reads == ((["early"] if adopt else []) + ([] if blocked else ["late"])))
    _require(env.guard.observed == 3 and env.guard.latest["state"] == "answer")
    if adopt:
        _require(env.guard.adopted["receipt"] == ("nonempty" if early else "empty"))
        _require(env.guard.evidence["shown"] == int(early))
        pending, final = env.guard.notes
        _require(pending["pending"] == [2] and pending["last"] == [])
        _require(final["pending"] == [] and final["source"] == 1)
        (item,) = final["last"]
        expected = "repeat_text" if blocked else "nonempty" if late else "empty"
        _require(item["issued"] == 2 and item["turn"] == 2 and item["state"] == expected)
        _require("shown" not in item if blocked else item["shown"] == int(late))
    else:
        _require(not env.guard.notes and env.guard.source is None)
    return records, blocked, len(reads)


def _measure(early, late, adopt, blocked, reads):
    _require(not blocked or adopt)
    _require(reads == int(adopt) + int(not blocked))
    return Counter(
        cases=1,
        requests=2,
        reads=reads,
        first_pages=int(adopt),
        pending_alerts=int(adopt),
        late_pages=int(not blocked),
        blocked=int(blocked),
        positive_late=int(late and not blocked),
        negative_late=int(not late and not blocked),
        missed_appearance=int(blocked and late and not early),
        missed_disappearance=int(blocked and early and not late),
    )


def reproduce(source, logs_source, cache_source):
    _require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    ctx = Box(
        source=source,
        logs=pages.pinned._load(logs_source),
        count=case.cache.load(cache_source),
        program=loop._compile(source, True, shadow=True),
    )
    groups = {}
    for omit in (False, True):
        totals = {"observe": Counter(), "adopt": Counter()}
        for early, late in product((False, True), repeat=2):
            planned = []
            for key, adopt in (("observe", False), ("adopt", True)):
                records, blocked, reads = _arm(ctx, early, late, omit, adopt)
                _require(blocked == (adopt and not omit))
                totals[key].update(_measure(early, late, adopt, blocked, reads))
                planned.append(records["late"][0])
            _require(holmes_io._same_json(*planned))
        groups["omitted_null" if omit else "explicit_null"] = totals
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": loop._VERSIONS,
        "counter_source": case.cache.SHA,
        "synthetic": True,
        "model_calls": 0,
        "schedules": groups,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("source", "logs-source", "cache-source", "out"):
        parser.add_argument("--" + label, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        data = reproduce(args.source, args.logs_source, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - do not emit fixture calls or local paths
        parser.exit(2, "Could not verify paired fixed-window log reads.\n")
    print(json.dumps(data["schedules"]))


if __name__ == "__main__":
    main()
