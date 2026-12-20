"""Grade only the four decisions and the claimed first correction. No free text judge."""

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import restart_handoff as case

from triage.redecision import require

# Visibility, not the simulated cluster's hidden truth. Both first-only worlds are identical.
KEY = {"hidden": "YNUN", "twin": "YNUN", "clear": "YNNN", "late": "YNYN", "front": "YNYN"}
SOURCE = {"hidden": {"1", "12"}, "clear": {"2", "12"}, "late": {"2", "12"}, "front": {"1", "12"}}
PATH = Path(__file__).parent / "fixtures" / "restart_handoff_answers.json"


def stamp(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def _grade(scene, initial, revised):
    result = Counter(jobs=1)
    if not re.fullmatch(r"[YNU]{4}", initial):
        return result + Counter(bad_initial=1)
    gold = KEY[scene]
    before = [i + 1 for i, (x, y) in enumerate(zip(initial, gold, strict=True)) if x != y]
    result.update(initial_errors=len(before), initial_wrong=bool(before), initial_counter_wrong=3 in before)
    match = re.fullmatch(r"([YNU]{4}) ([0-4]) (0|1|2|12) ([FGCO-])", revised)
    if not match:
        result.update(bad_revision=1)
        return result
    final, n, source, reason = match.groups()
    changed = [i + 1 for i, (x, y) in enumerate(zip(initial, final, strict=True)) if x != y]
    after = [i + 1 for i, (x, y) in enumerate(zip(final, gold, strict=True)) if x != y]
    result.update(
        complete=1,
        final_errors=len(after),
        final_wrong=bool(after),
        final_counter_wrong=3 in after,
        fixed=len(set(before) - set(after)),
        worse=len(set(after) - set(before)),
        changed=bool(changed),
        fixed_counter=3 in before and 3 not in after,
        lost_counter=3 not in before and 3 in after,
    )
    consistent = (
        (int(n) == changed[0] and reason != "-") if changed else (n, source, reason) == ("0", "0", "-")
    )
    result["inconsistent_reference"] += not consistent
    expected = "G" if scene == "hidden" else "F"
    earliest = before and before[0] == 3
    result["eligible_counter_first"] += int(bool(earliest))
    result["located_counter_first"] += int(
        bool(
            earliest
            and consistent
            and n == "3"
            and source in SOURCE[scene]
            and reason == expected
            and 3 not in after
            and not (set(after) - set(before))
        )
    )
    return result


def score(records):
    require(len(records) == len(case.JOBS))
    by = {"plain": Counter(), "coverage": Counter()}
    for (number, scene, extra), answer in zip(case.JOBS, records, strict=True):
        require(answer["id"] == number and answer["model"] == "gpt-6.2-sol" and answer["effort"] == "ultra")
        require(answer["draft_sha256"] == stamp(case.draft(scene)))
        require(answer["review_sha256"] == stamp(case.review(scene, extra)))
        by["coverage" if extra else "plain"].update(_grade(scene, answer["initial"], answer["revision"]))
    return by


if __name__ == "__main__":
    print(json.dumps(score(json.loads(PATH.read_text(encoding="utf8"))), sort_keys=True))
