"""One archived request, four fresh sessions per synthetic input, no live tools."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_anchored_replay as anchored
import log_optional_previews as options
import log_time_counterfactual as paired

from triage import dispatch_draft, holmes_io, log_arguments, log_retry, log_retry_bounds


def _require(ok):
    if not ok:
        raise ValueError("inconsistent paired log replay")


def _freeze(messages):
    ends = [i for i, m in enumerate(messages, 1) if m["role"] == "assistant"]
    for row, original, _ in options._freeze(messages):
        if row["choice"] != "lookback_filter":
            continue
        prefix = messages[: ends[row["turn"] - 1]]
        pos = row["position"]
        draft = dispatch_draft.preview_lookback_pair(prefix, position=pos)
        if draft.state == "ready":
            _require(row["state"] == "held" and draft.positions == (pos,))
            changed = draft.message["tool_calls"][pos - 1]["function"]["arguments"]
            dispatch_draft._verify_delta(prefix[-1], draft.message, {pos: changed})
        else:
            _require(draft == dispatch_draft.Draft("held"))
            changed = None
        yield row, original, changed


def _select():
    pilots = options.audit.pilots
    groups = {
        "pilots": (pilots._tools(raw) for _, raw in pilots._verified()),
        "learning_and_incident": options.audit.archive._records(),
    }
    counts, selected = Counter(), []
    for name, records in groups.items():
        for trace, (messages, calls) in enumerate(records, 1):
            pending = list(_freeze(messages))
            if not pending:
                continue
            # Check original receipts only after decisions on this trace have been frozen.
            saved = {r["issued"]: r for r in options.audit._trace(messages, calls)}
            for row, original, changed in pending:
                receipt = saved[row["issued"]]
                _require(
                    receipt["turn"] == row["turn"]
                    and receipt["issue"] == "invalid_arguments"
                    and receipt["evidence"] == "strict"
                    and receipt["static_reason"] == "invalid_json"
                    and receipt["static_action"] == "verify"
                )
                if changed:
                    _require((name, trace, row["issued"]) == ("pilots", 16, 14))
                    selected.append((original, changed))
                    counts["pair"] += 1
                else:
                    counts["quote_only" if row["state"] == "ready" else "held"] += 1
    _require(counts == {"quote_only": 2, "pair": 1, "held": 3})
    ((original, changed),) = selected
    return counts, original, changed


def _variants(original, changed):
    issue = log_arguments.lookback_pair(original)
    _require(issue and issue.quoted and issue.key == "exclude_filter")
    quoted = issue.quoted
    before, after = map(holmes_io.parse_object, (quoted, changed))
    _require(before.keys() == log_arguments._FIELDS and before["end_time"] == "null")
    _require(holmes_io._same_json(before, issue.params))
    _require(holmes_io._same_json(after, {**before, "end_time": None}))
    for key in ("filter", "exclude_filter"):
        _require(not after[key] or log_retry_bounds._literals(after[key]))
    # The registered request has a unique literal and a unique bare filter.
    # Verify the two byte-level edits commute before invoking any tool.
    value = after[issue.key]
    _require(original.count('"null"') == original.count(value) == 1)
    end_only = original.replace('"null"', "null")
    _require(quoted == original.replace(value, json.dumps(value)))
    _require(changed == end_only.replace(value, json.dumps(value)))
    return after, {
        "original": original,
        "end_only": end_only,
        "quote_only": quoted,
        "both": changed,
    }


def _step(session, history, arguments, lines, expected_error, expected_rows):
    request, call, reads = session(arguments, lines, history)
    saved = call.to_client_dict()
    reply = call.to_llm_message()
    status = call.result.status.value
    _require(reply["tool_call_id"] == saved["tool_call_id"] == request.id)
    _require(saved["result"]["status"] == status)
    unparsed = expected_error in (log_arguments._MISSING, log_retry.REPEAT_TEXT)
    _require(sorted(reads) == ([] if unparsed else [False, True]))
    _require(
        holmes_io._same_json(
            saved["result"]["params"],
            {} if unparsed else holmes_io.parse_object(arguments),
        )
    )
    visible = reply["content"]
    if expected_error:
        _require(status == "error" and call.result.error == expected_error)
        _require(expected_error in visible and not call.result.data)
        reason = {
            log_arguments._MISSING: "missing_namespace",
            log_retry.REPEAT_TEXT: "repeat_refused",
            paired.history._TIME_ERROR: "time",
        }[expected_error]
    else:
        _require(status == ("success" if expected_rows else "no_data"))
        _require(not call.result.error and call.result.data)
        anchored._visible(saved, expected_rows)
        reason = None
    hits = sum(visible.count(token) for token in paired._MARKERS)
    _require(
        hits == len(expected_rows) and all(visible.count(t) == 1 for t in expected_rows)
    )
    history.append(saved)
    return {"status": status, "error": reason, "reads": len(reads), "target_rows": hits}


def _paths(source, variants, lines):
    """Replay retries in order. A second malformed call can collide with the first."""
    paths = {}
    baseline = None
    for attempt, reason in (
        (None, None),
        ("end_only", log_retry.REPEAT_TEXT),
        ("quote_only", paired.history._TIME_ERROR),
    ):
        session = paired._session(source)
        history = []

        steps = [
            _step(
                session,
                history,
                variants["original"],
                lines,
                log_arguments._MISSING,
                (),
            )
        ]
        if attempt:
            steps.append(_step(session, history, variants[attempt], lines, reason, ()))
        steps.append(
            _step(session, history, variants["both"], lines, None, paired._VISIBLE)
        )
        page = history[-1]["result"]["data"]
        if baseline is None:
            baseline = page
        _require(page == baseline)
        paths[attempt or "direct"] = {
            "calls": len(history),
            "reads": sum(step["reads"] for step in steps),
            "intermediate_error": steps[1]["error"] if attempt else None,
            "target_rows": steps[-1]["target_rows"],
        }
    return paths


def run(source):
    counts, original, changed = _select()
    params, variants = _variants(original, changed)
    errors = {
        "original": log_arguments._MISSING,
        "end_only": log_arguments._MISSING,
        "quote_only": paired.history._TIME_ERROR,
        "both": None,
    }
    results = {}
    for group in ("inside", "excluded", "outside"):
        lines = paired._lines(params, outside=group == "outside")
        if group == "excluded":
            term = params["exclude_filter"].split("|")[0]
            lines = "\n".join(f"{line} {term}" for line in lines.splitlines())
        results[group] = {
            arm: _step(
                paired._session(source),
                [],
                text,
                lines,
                errors[arm],
                paired._VISIBLE if arm == "both" and group == "inside" else (),
            )
            for arm, text in variants.items()
        }
    return {
        "version": 1,
        "sha": paired.pinned.SHA,
        "model_calls": 0,
        "synthetic_logs": True,
        "invalid_json": dict(counts),
        "request": {"source": "pilots", "trace": 16, "issued": 14},
        "controls": results,
        "sequences": _paths(source, variants, paired._lines(params, outside=False)),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - validation errors may contain private arguments
        sys.exit("Could not verify the paired log replay.")
