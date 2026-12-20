"""Keep feedback assignment private during grading and explicit in aggregate reports."""

from __future__ import annotations

from triage import (
    cart_experiment,
    coach_experiment,
    endpoint_experiment,
    holmes_io,
    log_arguments,
    log_status_run,
    prompt_frame,
)

# Batch modes select the group even if no tool emitted a hint.
POLICIES = (cart_experiment, endpoint_experiment, coach_experiment)
LOG = "log_feedback_mode"
NONE = "no-feedback"
_MODES = {
    cart_experiment.MODE: (cart_experiment.feedback.MODE,),
    endpoint_experiment.MODE: (endpoint_experiment.feedback.MODE,),
    coach_experiment.MODE: coach_experiment.feedback.MODES,
    LOG: (log_arguments.HINT_MODE,),
}
_COUNTS = {p.MODE: p.COUNT for p in POLICIES}
FIELDS = frozenset((*_MODES, *_COUNTS.values(), *log_status_run.FIELDS))


def _mode(record):
    if log_status_run.FIELDS.intersection(record):
        raise ValueError("single-run log status is not a batch assignment")
    modes = _MODES.keys() & record.keys()
    if not modes:
        return None
    if len(modes) == 1:
        field = next(iter(modes))
        if record[field] in _MODES[field]:
            return field
    raise ValueError("invalid or mixed feedback modes")


def assignment(record):
    """Project a final index row or a private key entry. Reject partial declarations."""
    mode = _mode(record)
    count = _COUNTS.get(mode)
    if FIELDS.intersection(record) != {f for f in (mode, count) if f is not None}:
        raise ValueError("incomplete feedback assignment")
    if count and not holmes_io.valid_counter(record[count]):
        raise ValueError("invalid feedback count")
    return {f: record[f] for f in (mode, count) if f is not None}


def check_plan(plan, rows, known):
    prompt_frame.check_plan(plan, rows, known)
    mode = _mode(plan)
    if FIELDS.intersection(plan) != ({mode} if mode else set()):
        raise ValueError("unexpected hint count in batch plan")
    if mode and not known:
        raise ValueError("feedback requires a complete registered batch")
    if mode in _COUNTS and plan.get("prompt") not in ("auto", "v4"):
        raise ValueError("feedback requires a V4 plan")
    for row in rows:
        if _mode(row) != mode or (mode and row[mode] != plan[mode]):
            raise ValueError("feedback differs from batch plan")
        assignment(row)
        if mode and not row.get("dispatch"):
            raise ValueError("missing feedback dispatch")
        for policy in POLICIES:
            try:
                policy.check_index(row, plan.get(policy.MODE))
            except SystemExit as exc:
                raise ValueError("invalid feedback index") from exc


def verified_assignment(data):
    """Project one raw archive, never accepting a count reported by the archive itself."""
    mode = _mode(data)
    if log_arguments.marked(data) != (mode == LOG):
        raise ValueError("unmarked log feedback")
    fields = {mode: data[mode]} if mode else {}
    for policy in POLICIES:
        error, count = policy.check(data, data.get(policy.MODE))
        if error:
            raise ValueError("unverified feedback answer")
        if count is not None:
            fields[policy.COUNT] = count
    return fields


def check_answer(data, row, scenario):
    """Recompute counts at packet creation, before any private metadata is sealed."""
    fields = assignment(row)
    if prompt_frame.RECEIPT in row or prompt_frame.RECEIPT in data:
        wanted = row.get(prompt_frame.RECEIPT)
        if wanted not in ("v3", "v4") or not prompt_frame.matches(data, wanted):
            raise ValueError("bare prompt differs from answer")
    if verified_assignment(data) != fields:
        raise ValueError("feedback differs from answer")
    if _mode(row) in _COUNTS and (
        scenario.get("pool") != "learn"
        or scenario.get("split") == "holdout"
        or scenario.get("app", "boutique") != "boutique"
        or str(scenario.get("bank", "4")) != "4"
        or row["tool_calls"] != len(data.get("tool_calls") or [])
    ):
        raise ValueError("inconsistent learning feedback record")
    return fields


def check_link(row, link):
    fields = assignment(row)
    if assignment(link) != fields or (fields and link.get("plan_known") is not True):
        raise ValueError("feedback differs from grading key")


def version(record):
    mode = _mode(record)
    return record[mode] if mode else NONE


def groups(key):
    """One key per feedback policy, retaining all repeats including unexposed runs."""
    grouped = {}
    for code, link in key.items():
        assignment(link)
        grouped.setdefault(version(link), {})[code] = link
    return grouped


def exposure(group):
    """Log-argument feedback has a mode but no verified per-run counter."""
    if len({version(link) for link in group.values()}) != 1:
        raise ValueError("expected one feedback group")
    count = _COUNTS.get(_mode(next(iter(group.values()))))
    if not count:
        return {}
    counts = [link[count] for link in group.values()]
    return {"runs_with_hints": sum(n > 0 for n in counts), "verified_hints": sum(counts)}
