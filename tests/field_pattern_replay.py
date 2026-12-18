"""Check label test() filters using only literal string comparisons on scripted replies."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from field_selector_replay import _KEY, _SEL, _trial


def cases():
    for pattern in ("^shippingservice$", "^shipping", "pingservice$", "other|cart"):
        yield "impossible", _SEL, pattern, 1, 2
        yield "empty", _SEL, pattern, 0, 2
    for pattern in ("^paymentservice$", "^payment", "mentservice$", "ment|cart", "^cart$|^paymentservice$"):
        yield "partial", _SEL, pattern, 1, 2
        yield "partial", _SEL, pattern, 0, 2
        yield "valid", _SEL, pattern, 2, 2
    yield "impossible", "!" + _KEY, "service", 1, 1
    yield "impossible", _KEY + "!=cart", "^cart$", 1, 1
    yield "impossible", _KEY + "!=cart," + _KEY + "!=pay", "^cart$|^pay$", 1, 2
    yield "valid", _KEY + "!=cart", "cart", 1, 2
    yield "valid", _KEY + "!=cart", "^cart$|^pay$", 1, 2
    yield "valid", None, "^cart$|^pay$", 1, 2
    yield "valid", "zone=west", "^pay", 1, 2
    yield "unsupported", _SEL, "pay.*", 1, 2
    yield "unsupported", _SEL, "^pay$|", 1, 1


def trials():
    for kind, selector, pattern, count, total in cases():
        for wrapped in (False, True):
            if not count and not wrapped:
                continue
            predicate = f'.metadata.labels["{_KEY}"] | test({json.dumps(pattern)})'
            yield kind, selector, predicate, count, total, wrapped


def run():
    result = Counter()
    for kind, *args in trials():
        result[f"{kind}_{_trial(*args)}"] += 1
    return dict(result)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
