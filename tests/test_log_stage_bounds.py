"""Derive attainable bounds directly from small batches of synthetic log rows."""

from collections import defaultdict
from itertools import product

import pytest

from triage import log_stages

BITS = (False, True)
STAGES = ("include", "exclude", "window")


@pytest.mark.parametrize(
    "include,exclude,window,identical",
    [
        (include, exclude, window, identical)
        for include, exclude, window, identical in product(BITS, repeat=4)
        if not identical or (include and exclude)
    ],
)
def test_bounds_match_attainable_extrema(include, exclude, window, identical):
    # Each row says whether it matches each pattern and lies in the time window.
    options = [row for row in product(BITS, repeat=3) if not identical or row[0] == row[1]]
    groups = defaultdict(lambda: {stage: set() for stage in STAGES})
    for total in range(5):
        for rows in product(options, repeat=total):
            matched = [row for row in rows if not include or row[0]]
            remaining = [row for row in matched if not exclude or not row[1]]
            if any(not window or row[2] for row in remaining):
                continue  # The experiment starts from an empty result.
            key = total, len(matched), len(matched) - len(remaining)
            for removed, counts in groups[key].items():
                # Replay the original batch, including rows lost at the first stage.
                counts.add(
                    sum(
                        (removed == "include" or not include or hit)
                        and (removed == "exclude" or not exclude or not drop)
                        and (removed == "window" or not window or inside)
                        for hit, drop, inside in rows
                    )
                )

    for key, attainable in groups.items():
        actual = log_stages.bounds(*key, include=include, exclude=exclude, window=window, identical=identical)
        expected = {f"without_{stage}": [min(counts), max(counts)] for stage, counts in attainable.items()}
        assert actual == expected, key
