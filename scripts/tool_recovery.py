"""Compare retrospective repair choices against exhaustive synthetic interventions, never live actions."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from scripts import log_arguments_repro as upstream
from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from scripts import tool_intervention as trial
from triage import tool_followup

_METHODS = ("first", "all", "unmatched")
_SHIFT = ("log_recovered", "both_recovered")


def _require(ok):
    if not ok:
        raise ValueError("unexpected recovery control")


def _choose(record):
    """Use only the recorded branch. Later calls are visible by design in a post-investigation review."""
    view = tool_followup.audit(record)
    _require(view["state"] == "ready")
    rows = view["rows"]
    earliest = min((r["turn"] for r in rows), default=None)
    return {
        "first": sorted(r["call"] for r in rows if r["turn"] == earliest),
        "all": sorted(r["call"] for r in rows),
        "unmatched": sorted(r["call"] for r in rows if r["status"] != "exact"),
    }


def _case(turns, execute):
    selected = None

    def observe(plan):
        nonlocal selected
        raw, outcome = execute(plan)
        if selected is None:
            # The unmodified plan is always first. Freeze the three choices
            # before executing any edited branch or inspecting its outcome.
            _require(plan == turns)
            selected = _choose(raw)
            _require(selected.keys() == set(_METHODS))
        return raw, outcome

    result = trial._case(turns, observe)
    minimal = result["minimal_edits"]
    choices = {}
    for method, edits in selected.items():
        _require(isinstance(edits, list) and all(type(n) is int for n in edits))
        matches = [item for item in result["trials"] if item["edits"] == edits]
        _require(len(matches) == 1)
        row = matches[0]
        choices[method] = {
            "edits": edits,
            "complete": row["complete"],
            "minimal": edits in minimal,
            "blocked": row["blocked"],
            "complete_from": row["complete_from"],
        }
    return {
        "original_complete": result["trials"][0]["complete"],
        "trials": len(result["trials"]),
        "minimal_edits": minimal,
        "choices": choices,
    }


def _study(execute, names):
    cases = {name: _case(trial._CASES[name], execute) for name in names}
    summary = {
        "cases": len(cases),
        "trials": sum(row["trials"] for row in cases.values()),
        "incomplete": sum(not row["original_complete"] for row in cases.values()),
    }
    for method in _METHODS:
        choices = [case["choices"][method] for case in cases.values()]
        summary[method] = {
            "edits": sum(len(row["edits"]) for row in choices),
            "complete": sum(row["complete"] for row in choices),
            "recovered": sum(
                not case["original_complete"] and case["choices"][method]["complete"] for case in cases.values()
            ),
            "minimal": sum(row["minimal"] for row in choices),
            "blocked": sum(len(row["blocked"]) for row in choices),
        }
    return {"summary": summary, "cases": cases}


def experiment(execute, drift):
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": upstream.SHA,
        "jq_version": controls._VERSION,
        "stable": _study(execute, trial._CASES),
        "shifted": _study(drift, _SHIFT),
    }


def _page(parser, line):
    """Replay one timed line through the upstream parser, filters and metadata renderer."""
    args = trial._LOG
    wire = f"[{args['pod_name']}/server] 2025-01-01T00:00:47Z {line}"
    logs = retained._parse(parser, wire, args["pod_name"])
    bounds = tuple(retained._bound(args[k]) for k in ("start_time", "end_time"))
    page, _ = retained._page(parser, logs, [1], args, bounds, pinned.BASE + timedelta(minutes=2))
    return page[2]


def reproduce(source, jq):
    parser = pinned._load(source)
    normal = _page(parser, trial._LINE)
    changed = _page(parser, trial._LINE.replace("quantity=1", "quantity=2"))
    _require(
        normal == trial._PAGE and changed == normal.replace("quantity=1", "quantity=2") and normal != changed
    )
    api, other = trial._backend(source, normal), trial._backend(source, changed)

    def drift(number):
        # Only the input batch at position #3 changes. Repeated requests
        # still go through the same guard against the complete prior history.
        return (other, changed) if number == 3 else (api, normal)

    with controls._verified_jq(jq) as run:
        return experiment(
            lambda turns: trial._execute(api, run, turns),
            lambda turns: trial._execute(api, run, turns, log_at=drift),
        )


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = reproduce(args.source, args.jq)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except Exception:  # noqa: BLE001 - upstream errors may contain arguments
        cli.exit(2, "Cannot verify the pinned tools, synthetic recovery comparisons or output file.\n")
    print(json.dumps({k: report[k]["summary"] for k in ("stable", "shifted")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
