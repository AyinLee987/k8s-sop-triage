"""Attribute a cache write in the isolated, same-snapshot AddItem experiment."""

from __future__ import annotations


def _number(value):
    return type(value) is int and value >= 0


def review(
    *,
    complete,
    attempts,
    initial,
    added,
    observed,
    commits=None,
    target_commits=None,
    matched=False,
):
    """All attempts read the same initial value and propose the same positive change.

    complete requires coverage of the same key from the initial snapshot to
    the independent readback. Every writer must be one of these attempts and
    each attempt can replace the cache value at most once. A target count
    must be bound to that particular operation before it can be used.
    """
    result = {"target_committed": None, "net_delta": None, "basis": None, "next_check": "coverage"}
    if complete is not True:
        return result
    if not all(_number(x) for x in (attempts, initial, added, observed)) or attempts < 1 or added < 1:
        return {**result, "next_check": "quantities"}
    delta = observed - initial
    result["net_delta"] = delta
    mismatch = {**result, "next_check": "verify_snapshot"}
    if delta not in (0, added):
        return mismatch
    if commits is not None and (not _number(commits) or commits > attempts or bool(commits) != bool(delta)):
        return mismatch
    # No change means no successful positive replacement. With a change the
    # number of writes is anywhere from one to all, even when the final
    # quantity changed by a single increment.
    low = high = commits
    if commits is None:
        low, high = (1, attempts) if delta else (0, 0)
    if target_commits is not None and matched is True:
        if not _number(target_commits) or target_commits > 1:
            return mismatch
        if target_commits > high or target_commits + attempts - 1 < low:
            return mismatch
        committed, basis = bool(target_commits), "matched_commit"
    elif high == 0 or low == attempts:
        committed = low == attempts
        basis = "complete_counts" if commits is not None else "isolated_readback"
    else:
        return {**result, "next_check": "matched_commit"}
    return {**result, "target_committed": committed, "basis": basis, "next_check": None}
