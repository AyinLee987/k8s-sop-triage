"""Generate a self-contained timing investigation from 12 fixed, synthetic AddItem captures."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from itertools import combinations
from pathlib import Path
from subprocess import SubprocessError

from triage import cart_segment_review as review
from triage import holmes_io

from . import cart_segments as experiment
from . import cart_segments_capture as capture

HERE = Path(__file__).resolve().parent
SAMPLE = HERE / "cart_segments_sample.json"
_SHA = "f0a3e16a9f7a321a38a0ee2b3b2d8738a132012e964dcf7e2f93c69586922c25"
OPS = dict(zip("scrw", review.SOURCES, strict=True))
assert tuple(OPS.values()) == ("store", "caller", "read", "write")


def _require(value):
    if not value:
        raise ValueError("inconsistent cart timing replay")


def _validated(rows):
    raw = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    _require(hashlib.sha256(raw).hexdigest() == _SHA)
    return capture.validate(b'CART_SEGMENTS={"rows":' + raw + b"}")


def projection(total, history):
    """Materialize possible allocations from the revealed prefix, never the original intervals."""
    result = review.infer(total, history)
    fixed = {}
    for op, value in history:
        if op == "store":
            fixed["caller"] = total - value
        else:
            fixed[op] = value
    unknown = [name for name in review.PHASES if name not in fixed]
    remainder = total - sum(fixed.values())
    if answer := result["answer_ms"]:
        witnesses = [[answer[name] for name in review.PHASES]]
    else:
        # Extreme points, not a posterior distribution. A mixed split also
        # remains possible whenever there is more than one residual tick.
        witnesses = [
            [fixed.get(name, remainder if name == target else 0) for name in review.PHASES]
            for target in unknown
        ]
    choices = {}
    if len(history) < 3:
        for short, op in OPS.items():
            if any(q == op for q, _ in history):
                continue
            plan = review.at_dispatch(total, history, op, budget=3)
            if plan["already_resolved"]:
                state = "done"
            elif plan["loses_guarantee"]:
                state = "risk"
            else:
                state = "useful" if plan["informative"] else "redundant"
            choices[short] = state
    return {
        "count": result["assignments"],
        "need": result["reads_needed"],
        "witnesses": witnesses,
        "choices": choices,
        "observed": {key: value for op, value in history for key in OPS if OPS[key] == op},
    }


def _case(row):
    total, token, read = experiment._probe(row)
    states = {}
    # Dispatch order is rendered from the URL. For the current state, equal
    # sets of observations have the same solution and remaining budget.
    for length in range(4):
        for path in combinations(OPS, length):
            history = []
            for key in path:
                bound, op, value = read(OPS[key])
                _require(bound is token and op == OPS[key])
                history.append((op, value))
            states["".join(path)] = projection(total, history)
    return {"total": total, "states": states}


def _digest(text):
    return base64.b64encode(hashlib.sha256(text.encode("utf8")).digest()).decode("ascii")


def render(rows):
    cases = {row["request"]: _case(row) for row in _validated(rows)}
    data = json.dumps(cases, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    template = (HERE / "cart_segments_report.html").read_text(encoding="utf8")
    _require(template.count("@@DATA@@") == template.count("<script>") == template.count("</script>") == 1)
    output = template.replace("@@DATA@@", data)
    for tag, slot in [("script", "@@SCRIPT@@"), ("style", "@@STYLE@@")]:
        contents = output.split("<" + tag + ">")[1].split("</" + tag + ">")[0]
        _require(output.count(slot) == 1)
        output = output.replace(slot, _digest(contents))
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, help="optionally rerun the offline .NET capture")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a new filename")
    try:
        payload = holmes_io.parse_object(SAMPLE.read_bytes())
        _require(payload.keys() == {"rows"})
        rows = _validated(payload["rows"])
        if args.source is not None:
            _require(holmes_io._same_json(rows, _validated(capture.capture(args.source))))
        body = render(rows)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(body)
    except (OSError, ValueError, TypeError, RuntimeError, SubprocessError, IndexError, KeyError):
        parser.exit(2, "Cannot verify AddItem captures or write the timing replay.\n")
    print("12 synthetic AddItem requests, 3 observations per investigation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
