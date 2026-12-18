"""One remaining read, given explicitly bounded evidence goals and possible query scopes.

The caller is responsible for verifying the identities in 'seen', and for
describing an upper bound, not a prediction, in 'offers'.  None means an
unbounded candidate. No query, prompt, or hidden outcome enters this module.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Choice:
    state: str
    candidates: tuple[int, ...] = ()

    @property
    def issued(self):
        return self.candidates[0] if self.state == "unique" else None

    @property
    def exploratory(self):
        """Earliest option for a permitted read, without resolving any tie."""
        return self.candidates[0] if self.candidates else None


def choose(required, seen, offers):
    """Select only if exactly one prior action could finish the evidence goal.

    Keys are one-based issue numbers. Values may overlap and each must cover
    every outstanding goal on its own. Never join two requests into one read.
    """
    if type(required) is not frozenset or not required or type(offers) is not dict:
        raise ValueError("invalid evidence task")
    if type(seen) is not frozenset or not seen <= required:
        raise ValueError("invalid observation")
    for number, scope in offers.items():
        if type(number) is not int or number < 1:
            raise ValueError("invalid source")
        if scope is not None and (type(scope) is not frozenset or not scope <= required):
            raise ValueError("invalid scope")

    missing = required - seen
    if not missing:
        return Choice("complete")
    if any(scope is None for scope in offers.values()):
        return Choice("unknown_scope")
    possible = tuple(sorted(n for n, scope in offers.items() if missing <= scope))
    if not possible:
        return Choice("insufficient")
    return Choice("unique" if len(possible) == 1 else "ambiguous", possible)
