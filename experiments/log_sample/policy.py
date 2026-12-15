"""Deterministic follow-ups for a single question. No access to poll rows, IDs or labels."""

from __future__ import annotations

from dataclasses import dataclass

BUDGET = 4
POLICIES = ("moving", "wider", "fixed", "checkout", "split", "slow", "adaptive")
# A retrieval hint only. Actual route and latency are always parsed from the completion.
# Example JSON layouts can vary, so failing to retrieve a line never establishes absence.
SLOW = (
    r'"http\.resp\.took_ms"\s*:\s*"?0*'
    r'(?:1[89][0-9]|[2-9][0-9]{2}|[1-9][0-9]{3,})(?:\.[0-9]+)?(?=["\s,}]|$)'
)
CHECKOUT = r'"http\.req\.path"\s*:\s*"/cart/checkout"'


@dataclass(frozen=True)
class Context:
    # A synthetic incident gives the on-call operator an absolute observation
    # interval and query time. No assumption about historical prompt contents.
    seconds: int
    delay: int
    slow: int


@dataclass(frozen=True)
class Query:
    scope: str
    left: int
    right: int
    anchored: bool = True


@dataclass(frozen=True)
class Page:
    shown: int
    available: int
    slow_orders: int
    slow_other: int

    @property
    def truncated(self):
        return self.available > self.shown


def patterns(scope):
    return {
        "all": ("request complete", None),
        "checkout": (CHECKOUT, None),
        "slow": (SLOW, None),
        "slow_other": (SLOW, CHECKOUT),
    }[scope]


def choose(policy: str, context: Context, pages: tuple[Page, ...]) -> Query | None:
    """A shared first query, then at most three follow-ups. No private feedback channel."""
    if policy not in POLICIES:
        raise ValueError("unknown query policy")
    span, lag = context.seconds, context.delay
    if not pages:
        return Query("all", lag, span + lag, False)
    if len(pages) >= BUDGET or not context.slow or policy == "moving":
        return None
    if len(pages) == 1:
        if policy == "wider":
            return Query("all", 0, span + lag)
        scope = "checkout" if policy == "checkout" else "slow" if policy in ("adaptive", "slow") else "all"
        return Query(scope, 0, span)

    fixed = pages[1]
    if policy == "split" and fixed.truncated and span >= 2:
        # Both endpoints are inclusive. Do not drop subsecond rows between the two queries.
        mid = span // 2
        return Query("all", 0, mid) if len(pages) == 2 else Query("all", mid, span)
    if policy != "adaptive":
        return None

    if fixed.truncated:
        # Look directly for a counterexample before spending the last slot on an older page.
        if len(pages) == 2:
            return Query("slow_other", 0, span)
        if pages[2].slow_other:
            return None
        return Query("slow", 0, span // 2) if span >= 2 else None

    # Only widen the slow search if the original view is inconsistent with the expected count.
    # An exact count is a stopping heuristic for retrieval, never a proof of sample membership.
    if lag and fixed.slow_orders + fixed.slow_other != context.slow:
        if len(pages) == 2:
            return Query("slow", -lag, span + lag)
        if pages[2].truncated and not pages[2].slow_other:
            return Query("slow_other", -lag, span + lag)
    return None
