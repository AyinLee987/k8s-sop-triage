"""Render the exact sequence of anonymous pages read for each calibrated owner experiment."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.trajectory_review import write
from triage.holmes_io import read_response

from . import refusal_followup as policy


def trace(block, arm):
    base = policy.previous._http(block[arm])
    steps = [["baseline", base["rejected_ms"], base["ok_ms"]]]
    source = policy._reader(block, arm)

    def record(name):
        page = source(name)
        if name == "slot":
            steps.append([name, None, [v / 1000 for v in page]])
        else:
            steps.append([name, page["rejected_ms"], page["ok_ms"]])
        return page

    result = policy.investigate(base, record)
    if [s[0] for s in steps[1:]] != result["reads"] or result["verdict"] != policy._EXPECTED[arm]:
        raise ValueError("unexpected calibration path")
    return {"steps": steps, "verdict": result["verdict"]}


def project(data):
    policy.lab.check(data)
    return {
        "orders": data["orders"],
        "rounds": [{arm: trace(block, arm) for arm in policy._EXPECTED} for block in data["trials"]],
    }


def render(batches):
    if not 1 <= len(batches) <= 8:
        raise ValueError("provide 1 to 8 runs")
    rows = json.dumps([project(data) for data in batches], allow_nan=False, separators=(",", ":"))
    html = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    return html.replace("<!--OBSERVATIONS-->", rows.replace("<", r"\u003c"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("runs", nargs="+", type=Path, help="one or more calibrated --owners trials.json")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if len(args.runs) > 8:
        parser.error("at most 8 runs")
    write(args.out, render([read_response(path) for path in args.runs]))


if __name__ == "__main__":
    main()
