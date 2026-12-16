"""Fixed pilot exit codes. No environment messages or provider output belong in usage records."""

FIELD = "environment_stage"
CODES = {"health": 40, "injection": 41, "confirmation": 42, "reset": 43}


def stage(exit_code):
    if type(exit_code) is not int:
        return None
    return next((key for key, code in CODES.items() if code == exit_code), None)


def validate(item, *, receipt=False):
    """Allow old records without a stage. Never guess a stage from a historical exit code."""
    if FIELD not in item:
        return None
    saved = item[FIELD]
    failed = item.get("state") == "failed" if receipt else item.get("error") == "pilot_exit"
    if not failed or not isinstance(saved, str) or saved != stage(item.get("exit")):
        raise ValueError("inconsistent pilot environment stage")
    return saved


def matches(row, receipt):
    expected = validate(row)
    actual = validate(receipt, receipt=True)
    # An indexed failure written just before a crash still has a reserved receipt.
    return receipt.get("state") == "reserved" or expected == actual
