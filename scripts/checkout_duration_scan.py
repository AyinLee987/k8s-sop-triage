"""R229. Flag numeric capacity violations without inferring sample membership."""

import re

_CHECKOUT = re.compile(r"下单|结账|结算|checkout|place[_ -]?order", re.IGNORECASE)
_SEP = r"[ \t]*[,，、][ \t]*"
# Capture whole runs including malformed entries. Filtering invalid values first
# would leave a misleading suffix of a mixed list.
_TOKEN = r"[-+−]?[0-9]+(?:[.:：/–—~\-][0-9]+)*[ \t]*(?:[a-z]+|[%％]|毫秒|微秒|秒|分钟)?"
_SERIES = re.compile(rf"(?<![a-z0-9_.]){_TOKEN}(?:{_SEP}{_TOKEN})+", re.IGNORECASE)
_MS = re.compile(r"([0-9]+)[ \t]*(ms|毫秒)?", re.IGNORECASE)
_HEADING = re.compile(
    r"(?:[(（\[]\s*(?:ms|毫秒)\s*[)）\]]|毫秒|_ms)\s*[:：=]?\s*[\[【]?\s*$",
    re.IGNORECASE,
)


def _lists(line):
    for match in _SERIES.finditer(line):
        prefix = line[: match.start()].rstrip()
        if prefix.endswith(("-", "−", "–", "—", "~", "至", "+", "%", "％", "/", ".")):
            continue
        fields = [_MS.fullmatch(v.strip()) for v in re.split(_SEP, match.group())]
        if not all(fields):
            continue
        # Accept a single trailing unit, a unit on each item, or a unit label.
        if not fields[-1][2] and (
            any(f[2] for f in fields) or not _HEADING.search(prefix)
        ):
            continue
        if any(f[2] for f in fields[:-1]) and not all(f[2] for f in fields):
            continue
        if any(len(f[1]) > 18 for f in fields):
            continue
        yield [int(f[1]) for f in fields]


def scan(text, ticket):
    """Return one entry per readable sequence. A missing median leaves above null."""
    rows = []
    median = ticket.get("checkout_p50_ms")
    for number, line in enumerate(text.splitlines(), 1):
        if not _CHECKOUT.search(line):
            continue
        for values in _lists(line):
            above = None if median is None else sum(v > median for v in values)
            slow = sum(v >= 180 for v in values)
            flag = (
                above is not None and above > ticket["orders"] // 2
            ) or slow > ticket["slow"]
            rows.append(
                {
                    "line": number,
                    "n": len(values),
                    "above": above,
                    "slow": slow,
                    "flag": flag,
                }
            )
    return rows
