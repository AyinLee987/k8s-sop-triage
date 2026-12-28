"""Offline page bounds and count-unit candidates, with no reference judgments."""

import re

from scripts import request_lookup_demand as demand

DIGITS = dict(
    zip("一二两三四五六七八九十", (1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10), strict=True)
)
NUMBER = re.compile(
    r"(?<![\d.,零一二两三四五六七八九十百千万])(?P<n>\d{1,3}(?:,\d{3})+|\d+|[一二两三四五六七八九十])"
    r"[\s来多余\x60*~+]{0,8}(?:条|行|logs?\b|lines?\b)",
    re.IGNORECASE,
)


def numbers(text):
    return {
        DIGITS.get(m["n"]) or int(m["n"].replace(",", ""))
        for m in NUMBER.finditer(text)
    }


def range_counts(page):
    demand.counts(page)
    available = page.get("available", 0)
    removed = page["matched"] - page["excluded"] - available
    return removed, available, page["total"] - removed
