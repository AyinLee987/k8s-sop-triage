"""R418. Compare public handoff fields against the minute history visible at each step."""

import re

FIELDS = ("status", "db", "minute", "claim")
REASONS = ("current", "past", "expired", "gap", "empty")
DB = re.compile(r"db_[0-9]{3}")
MINUTES = {str(i) for i in range(361)}


def expected(rows):
    """A gap clears the previous alert. Only the last alert after it can survive."""
    if not rows:
        raise ValueError("empty minute history")
    previous = None
    last = None
    reason = "empty"
    for minute, value in rows:
        if (
            type(minute) is not int
            or not 0 <= minute <= 360
            or (previous is not None and minute != previous + 1)
        ):
            raise ValueError("invalid or nonconsecutive minute")
        previous = minute
        if value == "gap":
            last = None
            reason = "gap"
        elif value != "ok":
            if not isinstance(value, str) or not DB.fullmatch(value):
                raise ValueError("invalid minute observation")
            last = (minute, value)
    note = {"status": "omit", "db": "none", "minute": "none", "claim": "unknown"}
    if last is not None:
        seen, db = last
        age = previous - seen
        if age >= 15:
            reason = "expired"
        else:
            reason = "current" if age == 0 else "past"
            note.update(status=reason, db=db, minute=str(seen))
    return note, reason


def _public(answer):
    if (
        not isinstance(answer, dict)
        or answer.get("status") not in ("current", "past", "omit")
        or answer.get("claim") not in ("unknown", "closed", "recovered")
        or not isinstance(answer.get("db"), str)
        or (answer["db"] != "none" and not DB.fullmatch(answer["db"]))
        or not isinstance(answer.get("minute"), str)
        or (answer["minute"] != "none" and answer["minute"] not in MINUTES)
    ):
        raise ValueError("invalid R418 registration")
    # Internally inconsistent but well-formed records are still graded field by field.
    return {f: answer[f] for f in FIELDS}


def _summary(rows):
    return {
        "n": len(rows),
        "correct": sum(not row["wrong"] for row in rows),
        "errors": {f: sum(f in row["wrong"] for row in rows) for f in FIELDS},
    }


def score(cases, answers):
    """A step is correct only if all four fields match. Invalid calls stop scoring."""
    if not cases or cases.keys() != answers.keys():
        raise ValueError("missing or unmatched R418 cases")
    records = {}
    for k in sorted(cases):
        if len(cases[k]) != 3 or len(answers[k]) != 3:
            raise ValueError("expected three registrations")
        steps = []
        for i, rows in enumerate(cases[k], 1):
            wanted, reason = expected(rows)
            got = _public(answers[k][i - 1])
            steps.append(
                {
                    "step": i,
                    "reason": reason,
                    "expected": wanted,
                    "actual": got,
                    "wrong": [f for f in FIELDS if wanted[f] != got[f]],
                }
            )
        records[k] = {
            "first_error": next((r["step"] for r in steps if r["wrong"]), None),
            "first_correct_later": next(
                (r["step"] for r in steps[1:] if not r["wrong"]), None
            ),
            "steps": steps,
        }

    all_steps = [step for case in records.values() for step in case["steps"]]
    total = _summary(all_steps)
    return {
        "cases": records,
        "total": total,
        "by_step": {
            str(i): _summary([r for r in all_steps if r["step"] == i])
            for i in range(1, 4)
        },
        "by_reason": {
            s: _summary([r for r in all_steps if r["reason"] == s]) for s in REASONS
        },
        "stop": total["correct"] == total["n"],
    }
