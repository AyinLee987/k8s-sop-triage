"""Separate the right to finish publication of a V4 result from the right to start another pilot."""

from __future__ import annotations

from dataclasses import dataclass

from triage import scenario_selection, v4_inputs

CHANGED = "V4 inputs changed or are unavailable. Restore the original inputs or choose a new tag"
HISTORICAL = "historical V4 inputs are unverified. Choose a new tag"


@dataclass(frozen=True)
class Inputs:
    binding: dict | None
    catalog: list
    blocked: str | None = None

    def before_start(self, repo, ids, mode, scenarios, noises):
        if self.blocked:
            raise SystemExit(self.blocked)
        if self.binding is None:
            return
        try:
            current = scenario_selection.select(scenarios(split="all", source="all"), ids)
            catalog = [] if mode in ("", "none") else noises()
            if v4_inputs.capture(repo, current, ids, mode, catalog) != self.binding:
                raise SystemExit(CHANGED)
        except (KeyError, TypeError, ValueError, OSError, RecursionError):
            raise SystemExit(CHANGED) from None


def prepare(repo, ids, scenarios, mode, noises, previous, historical):
    """Read the catalog once for the initial selection, keyword grading and plan.

    For a journaled batch only the original population can explain a staged
    random draw. A changed or missing local catalog forbids new reservations.
    """
    try:
        selected = {sid for sid in ids if v4_inputs.selected(scenarios[sid])}
        original = v4_inputs.registered(previous) if previous is not None else None
    except (KeyError, TypeError, ValueError, OverflowError):
        raise SystemExit("invalid V4 batch inputs") from None
    if original is not None and (original["cases"].keys() != selected or mode != previous.get("noise")):
        raise SystemExit("V4 batch parameters changed. Restore the original batch")
    try:
        catalog = [] if mode in ("", "none") else noises()
    except (ValueError, OSError) as exc:
        # A V4 population cannot reconstruct draws for lab scenarios.
        if original is None or selected != set(ids):
            raise SystemExit(str(exc)) from None
        return Inputs(original, original["noise"], CHANGED)
    if not selected:
        return Inputs(None, catalog)
    if original is None and (previous is not None or historical):
        return Inputs(None, catalog, HISTORICAL)
    try:
        current = v4_inputs.capture(repo, scenarios, ids, mode, catalog)
    except ValueError as exc:
        if original is None:
            raise SystemExit(str(exc)) from None
        current = None
    if original is not None and current != original:
        return Inputs(original, catalog, CHANGED)
    return Inputs(current, catalog)
