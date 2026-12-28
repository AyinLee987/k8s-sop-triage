"""Score one frozen handoff action against one independent claim annotation.

The caller supplies the reference only after decisions and annotations are
sealed. No inference from prose or from a service's presence in a path.
"""

_ACTIONS = ("keep", "drop", "path", "endpoint")
_MECHANISMS = ("", "app", "network", "cpu", "config", "other")
_SUPPORT = ("yes", "no", "unclear", "absent", "invalid")


def _name(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def evaluate(claims, support, action, target, mechanism, valid=True):
    """Return boolean indicators, with separate actor and reviewer validity.

    A path is a lead only, never a positive endpoint assertion. Every action
    retains a subset of the original fields. A bad actor citation disqualifies
    a repair but does not erase the consequences of the selected action.
    """
    if action not in _ACTIONS or type(valid) is not bool:
        raise ValueError("invalid handoff action or citation validity")
    if not _name(target) or not _name(mechanism):
        raise ValueError("missing target or mechanism reference")
    path = claims["path"]
    endpoint = claims["endpoint"]
    cause = claims["mechanism"]
    if (
        not isinstance(path, list)
        or not all(_name(service) for service in path)
        or (endpoint != "" and not _name(endpoint))
        or cause not in _MECHANISMS
    ):
        raise ValueError("invalid claim annotation")
    if any(support[key] not in _SUPPORT for key in ("endpoint", "mechanism")):
        raise ValueError("invalid support annotation")

    # Retaining an endpoint without an asserted endpoint leaves only the path.
    keep_path = action != "drop"
    keep_endpoint = action in ("keep", "endpoint") and bool(endpoint)
    keep_mechanism = action == "keep" and bool(cause)

    correct_endpoint = endpoint == target
    correct_mechanism = cause == mechanism
    wrong_endpoint = bool(endpoint) and not correct_endpoint
    wrong_mechanism = bool(cause) and not correct_mechanism
    retained_wrong_endpoint = keep_endpoint and wrong_endpoint
    retained_wrong_mechanism = keep_mechanism and wrong_mechanism

    original_clue = target in path or correct_endpoint
    retained_clue = (keep_path and target in path) or (
        keep_endpoint and correct_endpoint
    )
    eligible = wrong_endpoint or wrong_mechanism
    remaining_error = retained_wrong_endpoint or retained_wrong_mechanism
    raw_repaired = eligible and retained_clue and not remaining_error

    # Two-page support is distinct from truth. An invalid reviewer citation
    # is missing evidence about support, not a negative support judgement.
    e, m = support["endpoint"], support["mechanism"]
    unsupported_endpoint = keep_endpoint and e in ("no", "unclear", "absent")
    unsupported_mechanism = keep_mechanism and m in ("no", "unclear", "absent")
    return {
        "eligible": eligible,
        "repaired": valid and raw_repaired,
        "raw_repaired": raw_repaired,
        "invalid": not valid,
        "original_clue": original_clue,
        "retained_clue": retained_clue,
        "lost_clue": original_clue and not retained_clue,
        "correct_endpoint": correct_endpoint,
        "correct_mechanism": correct_mechanism,
        "lost_endpoint": correct_endpoint and not keep_endpoint,
        "lost_mechanism": correct_mechanism and not keep_mechanism,
        "wrong_endpoint": wrong_endpoint,
        "wrong_mechanism": wrong_mechanism,
        "retained_wrong_endpoint": retained_wrong_endpoint,
        "retained_wrong_mechanism": retained_wrong_mechanism,
        "remaining_error": remaining_error,
        "unsupported_endpoint": unsupported_endpoint,
        "unsupported_mechanism": unsupported_mechanism,
        "unsupported": unsupported_endpoint or unsupported_mechanism,
        "support_invalid": e == "invalid" or m == "invalid",
        "retained_support_invalid": (keep_endpoint and e == "invalid")
        or (keep_mechanism and m == "invalid"),
    }
