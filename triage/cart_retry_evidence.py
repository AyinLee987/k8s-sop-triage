"""Compare two already verified log replies after a narrowly scoped cart hint.

A compatible second page can show new evidence for a previous completion.
Even exact agreement on the old lines cannot prove both reads saw one snapshot.
"""

from __future__ import annotations

import re
from collections import Counter

from triage import (
    cart_exclusion_retry,
    cart_feedback,
    cart_rpc_review,
    holmes_io,
    log_funnel,
    log_pages,
    log_preview,
    visible_failures,
)

# The only regular expression evaluated here is fixed, never copied from a request.
_WORD = re.compile(r"\bping\b", re.IGNORECASE)


def _page(params, body):
    counts = log_funnel.filtering(params, body)
    if not counts or counts["available"] != counts["shown"]:
        return None
    text, _ = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    lines = text.split("\n")
    if (
        len(lines) != counts["shown"]
        or lines != text.splitlines()
        or not visible_failures._single_origin(text, params)
        or not log_pages._frontend_scope(text, params)
        or not cart_exclusion_retry._admitted(text, params)
    ):
        return None
    # Match only exact earlier completion rows. The observation and BOTH
    # members of a pair are always validated on this page in isolation.
    outcomes = {
        lines[obs.completion_line - 1]: cart_rpc_review._group(obs)
        for obs in visible_failures.current_page(text, params)
        if (obs.method, obs.path, obs.status) == ("GET", "/cart", 500)
    }
    return counts, lines, outcomes


def _retained(params, original, updated):
    """Require the original ordered subsequence, including any duplicate log lines."""
    skip = [term for term in params["exclude_filter"].lower().split("|") if term != "ping"]
    prefix = f"{params['pod_name']}/server: "
    seen = 0
    for row in updated:
        if seen < len(original) and row == original[seen]:
            seen += 1
            continue
        content = row.removeprefix(prefix).lower()
        if "ping" not in content or _WORD.search(content) or any(term in content for term in skip):
            return False
    return seen == len(original)


def _compare(params, body, next_params, next_body):
    choice = cart_feedback._choice(params, body, retry=True)
    if not choice or choice[0] != "ping":
        return None
    expected = cart_exclusion_retry._candidate(params, body)
    if not expected or not holmes_io._same_json(expected, next_params):
        return None
    first, second = _page(params, body), _page(next_params, next_body)
    if not first or not second:
        return None
    before, old, pending = first
    after, new, current = second
    added = after["shown"] - before["shown"]
    if (
        not pending
        or any(outcome[0] != "unpaired" for outcome in pending.values())
        or any(before[k] != after[k] for k in ("total", "matched"))
        or not 0 <= added <= before["excluded"] - after["excluded"]
        or not _retained(params, old, new)
    ):
        return None
    resolved = Counter()
    conflicts = 0
    for line in pending:
        if line not in current:
            conflicts += 1
        elif current[line][0] == "caller":
            resolved[current[line][1]] += 1
    return {
        "added_rows": added,
        "prior_unpaired": len(pending),
        "resolved": resolved.total(),
        "unresolved": len(pending) - conflicts - resolved.total(),
        "conflicts": conflicts,
        "by_rpc": dict(sorted(resolved.items())),
    }


def compare(params, body, next_params, next_body):
    """Return per-page counts or None if the pages are not comparable. No tool invocation."""
    try:
        return _compare(params, body, next_params, next_body)
    except (KeyError, AttributeError, TypeError, IndexError, ValueError, RecursionError):
        return None
