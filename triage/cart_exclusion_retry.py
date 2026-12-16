"""Preview narrowing one literal after a visible cart evidence gap. No dispatch or source export."""

from __future__ import annotations

import re

from triage import cart_exclusion, cart_quote

# Mask simple, balanced groups and digit classes. A masked branch never
# serves as positive evidence. All other syntax is checked before splitting.
_GROUP = re.compile(r'\([-A-Za-z0-9_ /:"]+(?:\|[-A-Za-z0-9_ /:"]+)*\)')
_BRANCH = re.compile(r'[-A-Za-z0-9_ /:".]+')
_SITES = ("shippingservice.GetQuote", "currencyservice.Convert")


def accepts_both(value):
    """One common literal sufficient to admit both pinned frontend error wrappers."""
    if value is None:
        return True
    if not isinstance(value, str) or not value.isascii() or len(value) > 1024:
        return False
    if not value:
        return True
    branches = _GROUP.sub(".", value).replace("[0-9]", ".").lower().split("|")
    if not all(_BRANCH.fullmatch(part) for part in branches):
        return False
    fixed = [prefix + "rpc error: code = " for prefix, rpc in cart_quote._PREFIX.items() if rpc in _SITES]
    return any(
        "." not in part and (part in "request error" or all(part in text for text in fixed))
        for part in branches
    )


def _replacement(params):
    branches = params["exclude_filter"].split("|")
    if sum(s.lower() == "ping" for s in branches) != 1:
        return None
    # A different exclusion may still block the same fixed error message.
    other = "|".join(s for s in branches if s.lower() != "ping")
    rest = cart_exclusion.inspect({**params, "exclude_filter": other})
    if rest and set(rest["blocked"]).intersection(_SITES):
        return None
    value = "|".join(r"\b" + s + r"\b" if s.lower() == "ping" else s for s in branches)
    return value if len(value) <= 1024 else None


def plan(params, body):
    """Require a verified caller-supplied response. Counts are conditional on reusing the same input."""
    risk = cart_exclusion.inspect(params)
    if not risk or not risk["ping_overlap"]:
        return None
    observed = cart_exclusion.reply(params, body)
    if not observed or not observed.get("unpaired") or not observed["counts"]["excluded"]:
        return None
    counts = observed["counts"]
    upper = counts["available"] + counts["excluded"]
    limit = params["limit"]
    if not _replacement(params):
        reason = "other_exclusion"
    elif not accepts_both(params["filter"]):
        reason = "include"
    elif limit is None or upper > limit:
        reason = "display"
    elif not params["start_time"] or not params["end_time"]:
        reason = "window"
    else:
        reason = "word_boundary"
    return {
        "action": "preview" if reason == "word_boundary" else "review",
        "reason": reason,
        "unpaired": observed["unpaired"],
        "shown": counts["shown"],
        "available": counts["available"],
        "excluded": counts["excluded"],
        "upper": upper,
        "limit": limit,
    }


def _candidate(params, body):
    """Private, in-memory experiment helper. Never save the proposed request."""
    decision = plan(params, body)
    if not decision or decision["action"] != "preview":
        return None
    return {**params, "exclude_filter": _replacement(params)}
