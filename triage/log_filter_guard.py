"""Check a single planned log filter or a narrowly recoverable request. Never evaluate the pattern."""

from __future__ import annotations

from triage import holmes_io, log_retry_bounds, log_stages


def classify(params):
    """A nonempty answer needs a witness for at least one permitted include branch."""
    if not log_stages._scope(params):
        return "unsupported"
    inc, exc = params["filter"], params["exclude_filter"]
    if not (inc and exc):
        return "one"
    words = log_retry_bounds._literals(inc), log_retry_bounds._literals(exc)
    if None in words:
        return "opaque"
    if log_retry_bounds._possible(words, (True, False)):
        return "possible"
    return "contradiction"


def _warning(params, field=None):
    if classify(params) != "contradiction":
        return None
    return {"action": "verify", "source": "quoted" if field else "sent", "field": field}


def inspect(arguments):
    """Report a provable contradiction. No warning does not certify validity or matching data."""
    if type(arguments) is not str:
        return None
    try:
        params = holmes_io.parse_object(arguments)
    except (ValueError, RecursionError, OverflowError):
        from triage import log_arguments

        problem = log_arguments.diagnose(arguments)
        if problem is not None and problem.quoted:
            return _warning(problem.params, problem.key)
        return None
    return _warning(params)


def describe(info):
    prefix = "仅补双引号仍会得到空页。" if info["source"] == "quoted" else ""
    return prefix + "包含条件命中的每一行都会被排除。先确认要保留哪些行，仅扩大时间窗或增加行数无效。"
