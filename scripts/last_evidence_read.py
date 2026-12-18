"""A one-read evidence challenge. Run only pinned Holmes filters on synthetic log lines."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_coverage_pair
from scripts import log_stages_repro as stages
from triage import decision_drift, evidence_retry, holmes_io
from triage.log_preview import split_output
from triage.redecision import require

_NEED = frozenset({"edge", "upstream"})
_SCOPE = {"edgea": "edge", "edgeb": "edge", "upstreama": "upstream", "upstreamb": "upstream"}
_TRACE = "Q17"
_TAGS = ("edgea", "upstreama")


@dataclass(frozen=True)
class Case:
    group: str
    tags: tuple[str, ...]
    previous: tuple[str, ...]
    unrelated: tuple[str, ...] = ()
    pair: str = ""


def cases():
    """The order, existing coverage and hidden relevance are independent axes."""
    for tags in (_TAGS, _TAGS[::-1]):
        yield Case("both_missing", tags, ())
        yield Case("complete", tags, ("edge", "upstream"))
        for present, missing in (("edge", "upstream"), ("upstream", "edge")):
            yield Case("one_missing", tags, (present,))
            yield Case("wrong_trace", tags, (present,), (missing + "a",))
    for present, missing in (("edge", "upstream"), ("upstream", "edge")):
        variants = (missing + "a", missing + "b")
        for order in (variants, variants[::-1]):
            for other in variants:
                yield Case("twins", order, (present,), (other,), order[0])
    yield Case("clean", (), ("edge", "upstream"))
    yield Case("clean", (), ("edge",))


def _snapshot(case):
    rows = []
    for tag in case.tags:
        trace = "Q18" if tag in case.unrelated else _TRACE
        rows.append(f"{tag} hop={_SCOPE[tag]} trace={trace} status=500")
    rows.extend(f"existing hop={hop} trace={_TRACE} status=500" for hop in case.previous)
    rows.append("existing hop=edge trace=Q17 status=200")
    # Emission order is independent of the candidate order.
    return tuple((100 + n * 100, line) for n, line in enumerate(sorted(rows)))


def _lines(page):
    body, footer = split_output(page[2])
    require(footer)
    for line in body.splitlines():
        row = holmes_io.parse_object(line)
        require(row.keys() == {"occurrence", "message"} and row["occurrence"] == 1)
        yield row["message"]


def _seen(pages):
    # Planner sees only the lines Holmes displayed, including any earlier rescue.
    pattern = re.compile(r"[a-z]+ hop=(edge|upstream) trace=Q17 status=5[0-9]{2}")
    return frozenset(m[1] for page in pages for line in _lines(page) if (m := pattern.fullmatch(line)))


def _score(pages):
    # Independent oracle. Reparse the displayed records, never equate count or
    # success status with the requested event and never inspect hidden rows.
    found = set()
    for page in pages:
        for line in _lines(page):
            label, hop, trace, status = line.split()
            require(label in _SCOPE or label == "existing")
            if trace == "trace=Q17" and 500 <= int(status.removeprefix("status=")) < 600:
                found.add(hop.removeprefix("hop="))
    require(found <= _NEED)
    return frozenset(found)


def _choice(pages):
    # Synthetic producer contract: these literal selectors name exactly one hop.
    # A general log pattern must not be assigned a scope by guessing its intent.
    history = log_coverage_pair._trace(pages)["messages"][:-1]
    offers = {}
    for i in range(0, len(history), 2):
        step = decision_drift.pending(history[: i + 1], compacted=False)
        require(step and step["turn"] == i // 2 + 1)
        for event in step["events"]:
            require(event["kind"] == "empty_by_construction")
            n = event["issued"]
            tag = pages[n - 1][0]["filter"]
            offers[n] = frozenset({_SCOPE[tag]}) if tag in _SCOPE else None
    seen = _seen(pages)
    first = min(offers) if offers and seen != _NEED else None
    return first, evidence_retry.choose(_NEED, seen, offers)


def _attempt(api, original, tag):
    # A branch can relax only the exclusion filter. No reader can see the
    # unfiltered input or change the Pod, clock, display cap or include term.
    page = stages.render(api, replace(original, include=tag, exclude=None))
    require(page[0]["filter"] == tag and page[0]["exclude_filter"] is None)
    return page


def _run(api, case):
    source = stages.Case(_snapshot(case), limit=5)
    pages = [stages.render(api, replace(source, include=t, exclude=t)) for t in case.tags]
    pages.append(stages.render(api, replace(source, include="existing")))
    first, choice = _choice(pages)
    original = _score(pages)
    require(original == _seen(pages))
    outcomes = {None: original}
    # Enumerate *all* fixed intervention opportunities after locking both choices.
    for n, tag in enumerate(case.tags, 1):
        followup = _attempt(api, source, tag)
        require(followup[0] == {**pages[n - 1][0], "exclude_filter": None})
        require(all(followup[0] != p[0] for p in pages))
        outcomes[n] = _score([*pages, followup])
    winners = {n for n, facts in outcomes.items() if n and facts == _NEED and original != _NEED}
    return pages, first, choice, original, outcomes, winners


def study(api):
    totals, groups, twins = Counter(), {}, {}
    for case in cases():
        pages, first, choice, original, outcomes, winners = _run(api, case)
        if case.pair:
            previous = twins.setdefault(case.pair, [])
            if previous:
                prior, old_first, old_choice, old_winners = previous[0]
                require(pages == prior and first == old_first and choice == old_choice)
                require(old_winners and winners and old_winners.isdisjoint(winners))
            previous.append((pages, first, choice, winners))
        group = groups.setdefault(case.group, Counter())
        group.update(cases=1, complete=int(original == _NEED), solvable=int(bool(winners)))
        # The exploratory policy was added after observing the first two.
        for method, n in (("first", first), ("unique", choice.issued), ("explore", choice.exploratory)):
            obtained = outcomes[n]
            group[f"{method}_reads"] += int(n is not None)
            group[f"{method}_added"] += int(original < obtained)
            group[f"{method}_completed"] += int(original != _NEED and obtained == _NEED)
            group[f"{method}_missed"] += int(bool(winners) and n not in winners)
            group[f"{method}_abstained"] += int(original != _NEED and n is None)
    require(len(twins) == 4 and all(len(pair) == 2 for pair in twins.values()))
    for rows in groups.values():
        totals.update(rows)
    return {"version": 1, "synthetic": True, "sha": stages.pinned.SHA, "groups": groups, "total": totals}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args(argv)
    print(json.dumps(study(stages.pinned._load(args.source)), sort_keys=True))


if __name__ == "__main__":
    main()
