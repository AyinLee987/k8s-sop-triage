"""Preview narrowing one literal after a visible cart evidence gap. No dispatch or source export."""

from __future__ import annotations

import re

from triage import cart_exclusion, cart_quote, visible_failures
from triage.frontend_events import RPC_CODES
from triage.log_preview import split_output

# Mask simple, balanced groups and digit classes. A masked branch never
# serves as positive evidence. All other syntax is checked before splitting.
_GROUP = re.compile(r'\([-A-Za-z0-9_ /:"]+(?:\|[-A-Za-z0-9_ /:"]+)*\)')
_BRANCH = re.compile(r'[-A-Za-z0-9_ /:".]+')
_SITES = ("shippingservice.GetQuote", "currencyservice.Convert")


def _masked(value):
    """Reject unrecognized syntax before using individual alternatives as witnesses."""
    if not isinstance(value, str) or not value.isascii() or len(value) > 1024:
        return None
    branches = _GROUP.sub(".", value).replace("[0-9]", ".").lower().split("|")
    return branches if all(_BRANCH.fullmatch(part) for part in branches) else None


def accepts_both(value):
    """One common literal sufficient to admit both pinned frontend error wrappers."""
    if value is None or value == "":
        return True
    if not (branches := _masked(value)):
        return False
    fixed = [prefix + "rpc error: code = " for prefix, rpc in cart_quote._PREFIX.items() if rpc in _SITES]
    return any(
        "." not in part and (part in "request error" or all(part in text for text in fixed))
        for part in branches
    )


def _admitted(lines, params):
    """Find a sufficient witness on each displayed line without evaluating a saved pattern."""
    value = params["filter"]
    if not value:
        return True
    # Called only after _masked. Mask groups so no inner alternative can
    # serve as a witness. A literal dot character also satisfies a dot wildcard.
    branches = set(_GROUP.sub("\0", value).lower().split("|"))
    literals = [part for part in branches if "\0" not in part and "[" not in part]
    for raw in lines.splitlines():
        line = raw.removeprefix(f"{params['pod_name']}/server: ").lower()
        if any(part in line for part in literals):
            continue
        # Recognize fixed status field shapes from the *row*. Honor exact
        # spacing. A 500 field is not evidence for a 4xx-only alternative.
        if not any(
            f'{quote}http.resp.status":{space}{tail}' in branches
            for space, digits in re.findall(r'"http\.resp\.status":( ?)([0-9]{3})', line)
            for quote in ('"', "")
            for tail in ("[0-9]", "[0-9][0-9][0-9]", digits[0] + "[0-9][0-9]")
        ):
            return False
    return True


def _missing_errors(lines, params):
    """Count only gaps with no error row for this request, including out-of-order rows."""
    pod = params["pod_name"]
    facts, conflicts = {}, set()
    page = visible_failures._collect(lines, pod, pod, {}, facts, conflicts)
    without_error = {req: kinds for req, kinds in page.items() if "request error" not in kinds}
    return sum(
        (obs.method, obs.path, obs.status) == ("GET", "/cart", 500)
        for obs in visible_failures._observations(without_error, facts, conflicts)
    )


def _still_excluded(terms):
    """Veto losing every code for either site in a supported JSON layout."""

    def blocked(field):
        return any(term in field for term in terms)

    # Check each field separately. The RPC description is unknown, so
    # neither its content nor a closing quote may complete a match.
    for space in ("", " "):
        if blocked(f'"message":{space}"request error"') or blocked(f'"severity":{space}"error"'):
            return True
        for prefix, site in cart_quote._PREFIX.items():
            if site in _SITES:
                field = f'"error":{space}"{prefix}rpc error: code = '
                if all(blocked(field + code + " desc = ") for code in RPC_CODES.lower().split("|")):
                    return True
    return False


def _replacement(params):
    branches = params["exclude_filter"].split("|")
    if sum(s.lower() == "ping" for s in branches) != 1:
        return None
    # plan() already restricted the original expression to ASCII literals.
    other = {s.lower() for s in branches if s.lower() != "ping"}
    if other and _still_excluded(other):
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
    lines, _ = split_output(body.replace("\r\n", "\n").lstrip("\n"))
    if not _replacement(params):
        reason = "other_exclusion"
    elif not accepts_both(params["filter"]) or not _admitted(lines, params):
        reason = "include"
    elif _missing_errors(lines, params) != observed["unpaired"]:
        reason = "existing_error"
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
