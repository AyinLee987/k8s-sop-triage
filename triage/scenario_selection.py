"""Resolve one invocation's requested IDs without silently broadening it or shadowing another definition."""

from __future__ import annotations


def select(catalog, ids):
    """Require one definition per selected ID, including across splits, without filtering by permission."""
    if (
        not ids
        or any(not isinstance(sid, str) or not sid.strip() or sid != sid.strip() for sid in ids)
        or len({sid.casefold() for sid in ids}) != len(ids)
    ):
        raise ValueError("expected distinct known scenarios")
    wanted = set(ids)
    selected = {}
    for scenario in catalog:
        sid = scenario["id"]
        if sid in wanted:
            if sid in selected:
                raise ValueError("duplicate scenario definition for a selected id")
            selected[sid] = scenario
    if selected.keys() != wanted:
        raise ValueError("expected distinct known scenarios")
    return selected
