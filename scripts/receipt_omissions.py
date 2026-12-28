"""Check which already issued pages were shortened. Never print page bodies or citations."""

import csv
import json
import re

from scripts import p0_step_trial
from scripts.harness_session import digest, get
from triage.harness_reader import LIMIT, MARKER, clip

TARGETS = {"FL04-r2": 2, "FL09-r2": 2, "FL10-r1": 0, "FL10-r3": 2}


def fragments(original, received):
    if received != clip(original):
        raise ValueError("delivery mismatch")
    if original == received:
        return (original,)
    head = (LIMIT - len(MARKER)) // 2
    tail = LIMIT - len(MARKER) - head
    return original[:head], original[-tail:]


def hits(parts, quote):
    if not quote.strip():
        raise ValueError("empty quote")
    return sum(len(list(re.finditer("(?=" + re.escape(quote) + ")", s))) for s in parts)


def _source(body):
    params, _ = json.JSONDecoder().raw_decode(body.splitlines()[0].split(": ", 1)[1])
    (display,) = re.findall(r"^Display: Showing all ([\d,]+) filtered logs", body, re.MULTILINE)
    return int(display.replace(",", "")), params["limit"], bool(params.get("filter"))


def audit(folder):
    actions = p0_step_trial.execute(folder, audit=True)
    pages = {}
    registrations = {}
    rows = []
    for case, arm, record in sorted(actions, key=lambda x: x[:2]):
        path = folder / "review" / case / arm
        session = get(path / "session.json")
        replies = get(path / "replies.json")
        regs = registrations.setdefault(case, [])
        prompt = digest(get(path / "input.json")["prompt"])
        if prompt not in regs:
            regs.append(prompt)
        output = session["result"]
        issued, quote = output["issued"], output["quote"]
        calls = record["reads"]
        parts = {}
        lost = []
        for read in session["reads"]:
            i = read["issued"]
            raw = replies[i - 1]
            if pages.setdefault((case, i), raw) != raw:
                raise ValueError("inconsistent archive")
            parts[i] = fragments(raw, read["text"])
            if len(parts[i]) > 1:
                lost.append(i)
        if calls != list(parts) or issued not in parts:
            raise ValueError("unknown or repeated page")
        rows.append(
            {
                "case": case,
                "arm": arm,
                "prompt_group": regs.index(prompt) + 1,
                "pages": " ".join(map(str, calls)),
                "shortened": " ".join(map(str, lost)),
                "cited": issued,
                "visible_matches": hits(parts[issued], quote),
                "source_matches": hits((replies[issued - 1],), quote),
                "also_other": int(
                    any(hits(p, quote) for i, p in parts.items() if i != issued)
                ),
                "move": record["move"],
                "matches_action": int(record["move"] == TARGETS[case]),
            }
        )
    if len(rows) != 16 or sum(len(r["pages"].split()) for r in rows) != 30:
        raise ValueError("incomplete review")
    limits = {
        i: _source(page) for (case, i), page in pages.items() if case == "FL10-r1"
    }
    return rows, limits


def publish(rows, out):
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    import argparse
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    publish(audit(args.root)[0], sys.stdout)
