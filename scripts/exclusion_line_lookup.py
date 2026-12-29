"""Retrieve earlier lines for a specified not_causes entry, without incident labels."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction

from triage import holmes_io, trajectory

MODES = "ABC"


def aliases(inventory):
    names = set(inventory)
    forms = {s: s.removesuffix("service") for s in names}
    freq = Counter(forms.values())
    return {
        word: s
        for s, word in forms.items()
        if word not in names and len(word) >= 2 and freq[word] == 1
    }


SHORT = aliases(trajectory.SERVICES)
TERM = re.compile(
    r"(?<![a-z0-9_-])([a-z][a-z0-9_-]*)(?![a-z0-9_-])", re.ASCII | re.IGNORECASE
)


def names(text, short=False):
    out = set(trajectory.services(text))
    if short:
        for token in TERM.findall(text.lower()):
            if token in SHORT:
                out.add(SHORT[token])
    return frozenset(out)


def grams(text):
    text = "".join(text.lower().split())
    return frozenset(text[i : i + 2] for i in range(len(text) - 1))


@dataclass(frozen=True)
class Line:
    turn: int
    start: int
    size: int
    exact: frozenset[str]
    all_names: frozenset[str]
    tokens: frozenset[str]


def read(paper):
    last = max(paper, key=int)
    raw = paper[last]
    report, status = holmes_io.diagnosis_block(raw)
    if report is None:
        return status, [], []
    fence = holmes_io.json_fence(raw)
    stop = fence.body_start if fence else 0
    lines = []
    seen = set()
    for t in sorted(paper, key=int):
        text = paper[t] if t != last else raw[:stop]
        offset = 0
        for part in text.splitlines(keepends=True):
            content = part.strip()
            if content and content not in seen:
                seen.add(content)
                services = names(content, True)
                if services:
                    start = offset + len(part) - len(part.lstrip())
                    lines.append(
                        Line(
                            int(t),
                            start,
                            len(content),
                            names(content),
                            services,
                            grams(content),
                        )
                    )
            offset += len(part)
    return status, report.get("not_causes", []), lines


def retrieve(group, lines, mode):
    if mode not in tuple(MODES):
        raise ValueError("unknown mode")
    targets = names(group["object"])
    if not targets:
        return []
    why = grams(group["why"])
    candidates = []
    for line in lines:
        matched = targets & (line.exact if mode == "A" else line.all_names)
        if matched:
            compound = why | line.tokens
            similarity = Fraction(len(why & line.tokens), len(compound) or 1)
            candidates.append((line, matched, similarity))
    if mode == "C":
        # The target set is fixed inside one group, hence the denominator is constant.
        candidates.sort(
            key=lambda row: (-len(row[1]), -row[2], row[0].turn, row[0].start)
        )
    else:
        candidates.sort(key=lambda row: (row[0].turn, row[0].start))
    return candidates[:3]
