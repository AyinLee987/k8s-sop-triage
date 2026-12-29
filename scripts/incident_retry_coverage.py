"""Reconcile rejected reads against later server receipts, not inferred client knowledge."""

from itertools import islice

from scripts import harness_session as h
from scripts import incident_page_coverage as coverage
from scripts import incident_run as study
from triage import incident_reader as reader


def require(ok):
    if not ok:
        raise ValueError("cannot verify the rejected read")


def _prefix(source, pairs):
    previous = []
    for n, (row, body) in enumerate(pairs, 1):
        require(row["tool"] == "inspect")
        args, clock = row["arguments"], row["ms"]
        ok, actual = reader.reply(source, previous, "inspect", args, clock, paged=True)
        require(
            body == actual
            and row == reader.receipt(previous, "inspect", args, clock, ok, actual)
        )
        yield coverage._read(source, row, body, None)
        previous.append(row)


def compare(source, pairs, rejected):
    """One substitution at a time. The substituted body does not enter subsequent history."""
    pairs = list(pairs)
    reads = list(_prefix(source, pairs))
    require([q["issued"] for q, _, _ in reads if not q["ok"]] == list(rejected))
    result = []
    seen = set()
    for index, (item, rows, _) in enumerate(reads):
        if item["ok"]:
            seen.update(rows)
            continue
        original, error = pairs[index]
        args = original["arguments"].copy()
        require(
            set(args) == {"command", "key"}
            and error == "Read unavailable"
            and args["command"].startswith("logs ")
        )
        del args["key"]
        ok, page = reader.reply(
            source,
            [r for r, _ in pairs[:index]],
            "inspect",
            args,
            original["ms"],
            paged=True,
        )
        require(ok)
        corrected = {**item, "ok": ok, "arguments": args}
        view, target, tail = coverage._read(source, corrected, page, None)
        require(target)
        later = set()
        matched = None
        recovered = None
        for q, shown, left in reads[index + 1 :]:
            if not q["ok"]:
                continue
            later.update(shown)
            if matched is None and q["arguments"] == args:
                matched = q["issued"]
                require(
                    pairs[matched - 1][1] == page
                    and target == shown
                    and tail == left
                    and q["ranges"] == view["ranges"]
                )
            if recovered is None and target <= later:
                recovered = q["issued"]
        result.append(
            {
                "rejected": index + 1,
                "exact": matched,
                "first_covered": recovered,
                "outcome": "same"
                if matched
                else "other"
                if recovered
                else "partial"
                if later & target
                else "none",
                "page_lines": len(target),
                "earlier": len(target & seen),
                "later": len(target & later),
                "tail": len(tail),
                "tail_missing": len(tail - seen - later),
            }
        )
    gaps = {}
    for stream, text in source["logs"].items():
        count = len(text.splitlines())
        missing = count - sum(key == stream for key, _ in seen)
        if missing:
            gaps[stream] = missing
    return result, gaps


def audit(corpus, folder):
    """The 32-action prefix must come from the same immutable workspace and snapshot."""
    source = h.get(folder / "source.json")
    require(study.alias_objects(h.get(corpus)) == source)
    study.validate(source)
    pairs = list(islice(reader.replay(folder, source, paged=True), 32))
    require(len(pairs) == 32)
    return compare(source, pairs, range(7, 15))
