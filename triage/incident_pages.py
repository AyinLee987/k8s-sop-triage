"""Whole-line pages for frozen incident logs, with source coordinates for audit."""

from __future__ import annotations

if __package__:
    from . import incident_query
else:  # The standalone MCP reader puts this directory on sys.path.
    import incident_query


LIMIT_BYTES = 480_000


def _ranges(numbers: list[int]) -> list[list[int]]:
    spans = []
    for n in numbers:
        if spans and spans[-1][1] + 1 == n:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    return spans


def _continuation(args, start, count, remaining):
    following = dict(args, skip=start + count)
    footer = f"# oncall-page skip={following['skip']} remaining={remaining}"
    if "take" in args:
        following["take"] -= count
        footer += f" take={following['take']}"
    return following, footer


def describe(source: dict, args: dict) -> tuple[bool, str, dict]:
    """Return one response and its inclusive, pre-filter, one-based line ranges."""
    meta = {"ranges": [], "next_args": None, "remaining": 0}
    ok, text = incident_query.query(source, args)
    if not ok:
        return False, text, meta

    # Keep the bridge's exact unpaged rendering (including its empty sentinel).
    # Derive coordinates before filtering so identical lines stay distinguishable.
    words = args["command"].split()
    _, raw = incident_query._fetch(source, words)
    lines = raw.splitlines()
    include = args.get("include", "")
    matches = [n for n, s in enumerate(lines, 1) if include in s]
    start = slice(args.get("skip", 0), None).indices(len(matches))[0]
    selected = matches[start:]
    if "take" in args:
        selected = selected[: max(0, args["take"])]
    if words[0] != "logs" or len(text.encode("utf-8")) <= LIMIT_BYTES:
        meta["ranges"] = _ranges(selected)
        return True, text, meta

    # Count each complete line and its LF, including the LF before the ASCII
    # footer. Its length can change at decimal boundaries on either counter.
    size = 0
    best = None
    for count, n in enumerate(selected[:-1], 1):
        size += len(lines[n - 1].encode("utf-8")) + 1
        if size > LIMIT_BYTES:
            break
        remaining = len(selected) - count
        following, footer = _continuation(args, start, count, remaining)
        if size + len(footer) <= LIMIT_BYTES:
            best = count, following, footer
    if best is None:
        return False, "Log line too large for one page.", meta

    count, following, footer = best
    sent = selected[:count]
    body = "\n".join(lines[n - 1] for n in sent)
    meta.update(
        ranges=_ranges(sent), next_args=following, remaining=len(selected) - count
    )
    return True, body + "\n" + footer, meta


def query(source: dict, args: dict) -> tuple[bool, str]:
    """Read one page. Further pages need explicit requests from the caller."""
    ok, text, _ = describe(source, args)
    return ok, text
