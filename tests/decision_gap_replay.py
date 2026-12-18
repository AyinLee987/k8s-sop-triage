"""Challenge the first-gap audit with reply permutations and overlapping synthetic pages."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import permutations
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_cart_exclusion_retry import sample
from test_cart_gap_coach import filtered
from test_decision_log_windows_audit import _DONE, _ERROR, _page, _run
from test_log_recheck import _history

from scripts import decision_log_windows_audit as audit


def replay():
    out = Counter()
    sibling = _page({**_DONE, "http.req.id": "other"})
    for label, peer, want in (("suppressed", _page(_ERROR), 0), ("eligible", _page(_DONE), 1)):
        for pages in permutations([peer, filtered(_DONE), sibling]):
            original = _history(pages)[:-1]
            for order in permutations(original[1:]):
                stats = audit._measure([original[0], *order])
                out[label + "_cases"] += 1
                out[label + "_wrong"] += int(stats["offered_gaps"] != want or stats["risk_completion"] != want)
    first = sample()
    row = json.loads(first[1].splitlines()[0])
    for reverse in (False, True):
        for pages in permutations([first, _page(row, omitted=2)]):
            stats = _run(pages, reverse=reverse)
            out["exclusion_cases"] += 1
            out["wrong_limit"] += int(stats["limited_ping"] != 0 or stats["risk_ping"] != 1)
        for extra in (
            [_page({**_DONE, "message": "request started"})],
            [_page({**_DONE, "message": "request started"}), sibling],
        ):
            stats = _run([_page(_ERROR, _DONE)], extra, reverse=reverse)
            out["late_cases"] += 1
            out["missed_retirement"] += int(stats["paired_retired"] != 1)
    return dict(out)


if __name__ == "__main__":
    print(json.dumps(replay(), sort_keys=True))
