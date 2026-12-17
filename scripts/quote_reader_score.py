"""Replay the two frozen reader submissions against regenerated synthetic pages."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from scripts import quote_reader as task
from scripts import quote_report_trial
from triage import holmes_io, quote_statement

# UTF-8 LF sheets shown separately before scoring. Never expose the case names to readers.
_SHEETS = {
    "A": "43ad88d7e54a7cbba9f8f28db93a900d54c50b855a0653d273135a1bc517026c",
    "B": "fbc61dd4d406bd6bfdce73c582c70c3e85912630734388afda6d39f2063258e8",
}


def _require(ok):
    if not ok:
        raise ValueError("unverified quote reader trial")


def _decode(reply):
    if type(reply) is str and reply in ("T", "?"):
        return reply
    _require(type(reply) is list and len(reply) == 3 and type(reply[0]) is str)
    _require(all(type(x) is int and x > 0 for x in reply[1:]))
    return "F"


def _key(page, observations, grouped):
    # Use the displayed one-based positions directly, independently of the
    # application's unpacker and citation renderer.
    expected = {}
    for pos, row in enumerate(page["rows"], 1):
        _require(("requests" in row) == grouped and ("request" in row) != grouped)
        members = row["requests"] if grouped else [row["request"]]
        for member, key in enumerate(members, 1):
            _require(key not in expected and key in page["frontend"])
            expected[key] = [key, pos, member], row
    _require(len(page["frontend"]) == len(observations))
    result = []
    for claim in quote_statement.CLAIMS:
        first = None
        complete = True
        for key, obs in zip(page["frontend"], observations, strict=True):
            if key not in expected:
                complete = False
                continue
            location, row = expected[key]
            refuted = claim in quote_report_trial._FALSE[obs["case"]]
            missing = claim == "recovery" and obs["handled"] == 0
            verdict = False if refuted else None if missing else True
            _require(quote_statement._test(row, claim)[0] is verdict)
            if refuted and first is None:
                first = location
            if verdict is None:
                complete = False
        result.append(first or ("T" if complete else "?"))
    return result


def _grade(truth, submitted):
    _require(type(submitted) is list and len(truth) == len(submitted) == 5)
    counts = Counter(
        pages=1,
        claims=5,
        supported=0,
        unknown=0,
        counterexamples=0,
        correct_verdict=0,
        exact_witness=0,
        strict=0,
        unsupported_yes=0,
    )
    for ref, reply in zip(truth, submitted, strict=True):
        verdict, chosen = _decode(ref), _decode(reply)
        counts[{"T": "supported", "?": "unknown", "F": "counterexamples"}[verdict]] += 1
        counts["correct_verdict"] += int(chosen == verdict)
        counts["unsupported_yes"] += int(chosen == "T" and verdict != "T")
        counts["strict"] += int(reply == ref)
        counts["exact_witness"] += int(verdict == "F" and reply == ref)
    return counts


def measure(api, logs, panels, answers):
    sheets = task.collect(api, logs, panels)
    _require(type(answers) is dict and answers.keys() == sheets.keys())
    readers, formats = {}, {"grouped": Counter(), "plain": Counter()}
    for letter, sheet in sheets.items():
        raw = task.render(sheet).encode("utf8")
        _require(sha256(raw).hexdigest() == _SHEETS[letter])
        replies = answers[letter]
        _require(type(replies) is dict and replies.keys() == sheet.keys())
        readers[letter] = Counter(sheet_bytes=len(raw))
        for (label, page), index in zip(sheet.items(), task._ORDER, strict=True):
            grouped = (index in task._GROUPED_A) == (letter == "A")
            refs = _key(page, panels[index]["observations"], grouped)
            counts = _grade(refs, replies[label])
            readers[letter].update(counts)
            formats["grouped" if grouped else "plain"].update(counts)
    return {
        "sheets": _SHEETS.copy(),
        "dispatches": {"frontend": 16, "probes": 16},
        "readers": readers,
        "formats": formats,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "logs-source", "frontend", "answers", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        result = measure(
            task.coach_dispatch._dispatcher(args.source),
            task.log_window_repro._load(args.logs_source),
            task.quote_batch.capture(args.frontend),
            holmes_io.read_response(args.answers),
        )
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - suppress tool output, answers and paths
        parser.exit(2, "Cannot verify quote reader trial.\n")


if __name__ == "__main__":
    main()
