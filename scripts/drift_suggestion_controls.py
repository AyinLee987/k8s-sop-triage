"""Replay each explicit empty-page suggestion against independent pinned calls on the same rows."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from scripts import log_stages_repro as demo
from triage import log_suggestions
from triage.redecision import require


def examples():
    yield from demo.examples().items()
    yield from (
        ("all_after_clear", demo.Case(((0, "ok"), (500, "ok")), window=False)),
        ("only_cap", demo.Case(((0, "ok"), (500, "ok")), window=False, limit=1)),
        ("literal_subset", demo.Case(((0, "ok"),), include="err", exclude="ERROR", window=False)),
        ("literal_superset", demo.Case(((0, "Error"), (500, "ok")), include="error", exclude="ERR")),
        (
            "literal_or",
            demo.Case(((0, "OK"), (500, "Error")), include="err|warn", exclude="ERROR", window=False),
        ),
        ("some", demo.Case(((-200, "error"), (0, "ok"), (500, "ok")), limit=1)),
        ("two_meanings", demo.Case(((200, "error retry"), (0, "ok")), exclude="retry")),
        ("exclude_with_no_time", demo.Case(((1, "ok"),), include=None, exclude="ok", window=False)),
        ("time_no_cap", demo.Case(((-200, "ok"), (1300, "ok")), include=None, limit=None)),
    )


def reproduce(source):
    api = demo.pinned._load(source)
    rows = {}
    for name, case in examples():
        p, status, body = demo.render(api, case)
        note = log_suggestions.assess(p, body)
        if not note:
            require(status == "success" or not case.rows or (not case.include and not case.window))
            continue
        require(status == "no_data")
        values = {}
        for key, variant in (
            ("clear_include", replace(case, include=None)),
            ("clear_text", replace(case, include=None, exclude=None)),
            ("clear_time", replace(case, window=False)),
        ):
            if key not in note:
                continue
            args, _, text = demo.render(api, variant)
            logs = api._parse_kubectl_logs(None, demo._input(variant)).logs
            kept, eligible, *_ = api.filter_logs(logs, api.FetchPodLogsParams(**args))
            shown = len(demo.split_output(text)[0].splitlines())
            require(len(kept) == shown)
            for label, n in (("eligible", eligible), ("shown", shown)):
                lo, hi = note[key][label]
                require(lo <= n <= hi)
            values[key] = {"eligible": eligible, "shown": shown}
        rows[name] = {"note": note, "actual": values}
    return {
        "sha": demo.pinned.SHA,
        "synthetic": True,
        "cases": rows,
        "contrasts": sum(len(r["actual"]) for r in rows.values()),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(reproduce(parser.parse_args().source), sort_keys=True))
