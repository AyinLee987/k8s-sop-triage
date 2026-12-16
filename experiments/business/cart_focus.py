"""One additional Holmes lookup per visible cart failure, with matched missing-error controls."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import cart_focus, cart_gap_coach, holmes_io
from triage import tool_evidence as te

from . import cart_filter as f
from . import upstream

_SELECTORS = ("status", "cart_completion", "cart_status", "status_completion")
_ARMS = ("larger", "events", "id", "all_events")


def _exchange(page, cid):
    args, text, _ = page
    name = "fetch_pod_logs"
    meta = {"tool_name": name, "tool_call_id": cid}
    body = te._ECHO + json.dumps(args) + te._END + te._META + json.dumps(meta) + "\n" + text
    req = {"id": cid, "function": {"name": name, "arguments": json.dumps(args)}}
    return [
        {"role": "assistant", "tool_calls": [req]},
        {"role": "tool", "tool_call_id": cid, "name": name, "content": body},
    ]


def _freeze(page):
    history = _exchange(page, "first")
    note = cart_gap_coach.advise(history)
    f._require(note and note["decision"] == 2)
    choices = {}
    for refs in note["requests"]:
        (ref,) = refs
        line = ref["completion_line"]
        draft = cart_focus.preview(history, 1, line)
        f._require(draft and draft.params["limit"] == 3)
        choices[line] = draft.params
    return history, choices


def _actions(original, draft):
    # Only the visible first reply and one candidate are available here.
    events = {**original, "filter": f._QUERIES["both_events"]}
    return {
        "larger": {**original, "limit": 60},
        "events": events,
        "id": draft,
        "all_events": {**events, "limit": 60},
    }


def _eligible(arm, selector, done, missing):
    if arm == "larger":
        positions = f._eligible(selector)
    elif arm == "id":
        positions = range(done - 3, done + 1)
    else:
        positions = f._eligible("both_events")
    return tuple(i for i in positions if not (missing and i == done - 1))


def _judge(page, history, line, done, missing, arm):
    match = cart_focus.link(history, 1, line, _exchange(page, "second"))
    observed = f._score(page)
    target = done // 4 + 1
    recovered = target in observed["paired_request_numbers"]
    f._require(bool(match) == recovered and not (recovered and missing))
    if match:
        ref = match["later"]
        f._require(
            match["uses_id_filter"] == (arm == "id")
            and ref["issued"] == 2
            and ref["visible_from"] == 3
            and page[2][ref["completion_line"] - 1] == done
            and page[2][ref["error_line"] - 1] == done - 1
            and (ref["rpc"], ref["code"]) == f._OUTCOMES[target - 1]
        )
    return {
        "lookups": 1,
        "rows": observed["shown"],
        "target_recovered": int(recovered),
        "any_pair": int(observed["paired"] > 0),
        "other_pairs_only": int(not recovered and observed["paired"] > 0),
    }


def _batch(api, lines, order):
    initial = retained._parse(api, f._wire(lines, order), f._POD)
    sources = {None: initial}
    for done in (3, 7, 11, 15):
        alt = list(lines)
        alt[done - 1] = '{"message":"background"}'
        sources[done] = retained._parse(api, f._wire(alt, order), f._POD)
    before = {key: retained._fields(rows) for key, rows in sources.items()}
    trials = []
    for selector in _SELECTORS:
        visible = f._render(api, initial, order, selector, 3)
        history, choices = _freeze(visible)
        f._require(sorted(choices) == [n for n, i in enumerate(visible[2], 1) if i != 18])
        for line, draft in choices.items():
            actions = _actions(visible[0], draft)
            done = visible[2][line - 1]
            f._require(done in (3, 7, 11, 15))
            row = {"selector": selector, "line": line, "target": done // 4 + 1}
            for key, missing in (("present", False), ("missing", True)):
                rows = sources[done if missing else None]
                if missing:
                    alternative = f._render(api, rows, order, selector, 3)
                    f._require(holmes_io._same_json(list(visible), list(alternative)))
                outcome = {}
                for arm, args in actions.items():
                    positions = _eligible(arm, selector, done, missing)
                    page = f._render_checked(api, rows, order, args, positions)
                    outcome[arm] = _judge(page, history, line, done, missing, arm)
                row[key] = outcome
            trials.append(row)
    f._require(all(retained._fields(rows) == before[k] for k, rows in sources.items()))
    return trials


def _summarize(trials):
    total = sum(map(len, trials.values()))
    summary = {"targets": total, "same_first_reply": total, "followups": 2 * len(_ARMS) * total}
    for state in ("present", "missing"):
        summary[state] = {}
        for arm in _ARMS:
            counts = Counter()
            for batch in trials.values():
                for trial in batch:
                    counts.update(trial[state][arm])
            f._require(counts["lookups"] == total)
            summary[state][arm] = dict(counts)
    return summary


def _orders():
    # A three-row cap otherwise systematically hides the first failure.
    # Rotate whole requests while preserving each request's internal order.
    for label, order in f._SEQUENCES.items():
        for shift in range(4):
            yield f"{label}_{shift}", tuple((i + 4 * shift) % 16 if i < 16 else i for i in order)


def experiment(api, lines):
    f._check(lines)
    trials = {key: _batch(api, lines, order) for key, order in _orders()}
    counts = Counter(t["target"] for batch in trials.values() for t in batch)
    f._require(counts == {1: 22, 2: 22, 3: 22, 4: 22})
    return {"summary": _summarize(trials), "target_counts": [counts[k] for k in range(1, 5)], "trials": trials}


def run(source, holmes, repeats):
    f._require(type(repeats) is int and 1 <= repeats <= 20)
    api = pinned._load(holmes)
    result = experiment(api, f.capture(source))
    for _ in range(repeats - 1):
        f._require(holmes_io._same_json(result, experiment(api, f.capture(source))))
    return {
        "version": 1,
        "synthetic": True,
        "revision": upstream.REVISION,
        "holmes": pinned.SHA,
        "repeats": repeats,
        **result,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--holmes", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.holmes, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify cart follow-up observations.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
