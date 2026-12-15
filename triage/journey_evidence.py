"""Conclusions justified by an isolated basket experiment.

Only valid for this declared fault model: an atomic addition, a reliable checkout
of the full basket, equal prices and no competing writes. Never run this against
production logs. A None here denotes missing evidence, not a negative event.
"""

from __future__ import annotations

from itertools import product


def _model():
    for initial, (hop, added) in product(
        ((0, 0), (2, 0), (0, 2)), (("POST", False), ("POST", True), ("GET", True))
    ):
        final = initial[0] + (2 if added else 0), initial[1]
        yield hop, initial, added, final, 200 + 517 * sum(final)


HISTORIES = tuple(_model())


def _basket(value):
    if value is None:
        return None
    if type(value) is not list or len(value) != 2 or any(type(n) is not int for n in value):
        raise ValueError("expected an [A, B] quantity pair")
    return tuple(value)


def possible(hop=None, before=None, added=None, order=None, cents=None):
    if any(
        item is not None and type(item) is not kind for item, kind in ((hop, str), (added, bool), (cents, int))
    ):
        raise ValueError("invalid evidence type")
    seen = hop, _basket(before), added, _basket(order), cents
    histories = tuple(
        history
        for history in HISTORIES
        if all(fact is None or fact == value for fact, value in zip(seen, history))
    )
    if not histories:
        raise ValueError("evidence contradicts the isolated basket model")
    return histories


def common(histories):
    """Return a field only when every remaining history agrees on the entire field."""
    if not histories:
        raise ValueError("empty hypothesis set")
    answer = []
    for index in (0, 2, 3):
        options = {h[index] for h in histories}
        value = next(iter(options)) if len(options) == 1 else None
        answer.append(list(value) if isinstance(value, tuple) else value)
    return answer


def infer(hop, before, added, order, cents):
    return common(possible(hop, before, added, order, cents))
