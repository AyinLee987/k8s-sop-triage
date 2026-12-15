"""Predeclared second comparison. Look for a fast order when the slow count falls short."""

from . import policy

ARMS = (*policy.POLICIES, "complement")
# The first bank suggested the follow-up. Keep a separate seed for prospective evaluation.
DEVELOPMENT = (271828, 32)
REPLICATION = (314159, 64)


def choose(name, context, pages):
    if name != "complement":
        return policy.choose(name, context, pages)
    if len(pages) >= 2:
        view = pages[1]
        if not view.truncated and view.slow_orders + view.slow_other < context.slow:
            # A fast order can disprove the claim even if the slow non-order has rotated away.
            # Query the original interval once. With a positive delay this replaces time expansion.
            if len(pages) == 2:
                return policy.Query("checkout", 0, context.seconds)
            return None
    return policy.choose("adaptive", context, pages)
