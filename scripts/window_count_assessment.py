"""Score row count extraction without treating duplicate page conditions as new inputs."""

import csv
import hashlib
import json
import sys
from pathlib import Path

from scripts import window_count_extract as x
from scripts import window_count_preview as p

DOCS = Path(__file__).resolve().parents[1] / "docs"
HEAD = (
    "slot",
    "case",
    "events",
    "tokens",
    "cached",
    "output",
    "seconds",
    "valid",
    "total",
    "quotes",
    "accepted",
    "target",
    "raw_target",
    "quote_target",
    "exact_target",
    "rule_target",
    "rule_pages",
    "model_pages",
    "rule_equal",
    "model_equal",
    "rule_aligned",
    "model_aligned",
)


def labels(folder=DOCS):
    out = {}
    for i, k in enumerate("abc"):
        data = (
            (folder / f"WINDOW_TEXT_{k.upper()}.json")
            .read_bytes()
            .replace(b"\r\n", b"\n")
        )
        if hashlib.sha256(data).hexdigest() != x.HASHES[i]:
            raise ValueError("unexpected wording")
        service, minutes, n = x.CASES[i]
        for j, row in enumerate(json.loads(data.decode("utf-8-sig")), 1):
            out[f"{k}{j:02}"] = (row["text"], service, minutes, n, row["alert"])
    return out


def paired(service, minutes, value):
    # Same target, same display cap, one known time rejection or none.
    return [
        p.Page(
            1,
            1,
            2,
            service,
            service + "-123456789-abcde",
            minutes * 60,
            1,
            value,
            value,
            rejected,
            False,
        )
        for rejected in (1, 0)
    ]


def lookup(claims, context):
    return {pg.index for c in claims if (pg := p.bind(c, *context))}


def numbers(refs, service, mins, n):
    return any(
        r.service == service and r.seconds == mins * 60 and r.value == n for r in refs
    )


def raw_field(entry, service, mins, n):
    if (
        not isinstance(entry, dict)
        or entry.get("service") != service
        or not all(isinstance(entry.get(k), str) for k in ("duration", "number"))
    ):
        return False
    return x.integer(entry["duration"]) == mins and x.integer(entry["number"]) == n


def test_page(text, result, sample):
    original, service, mins, n, label = sample
    if original != text:
        raise ValueError("wrong text")
    refs = x.extract(text, result)[1]
    base = list(p.claims(text))
    predicted = [
        item
        for item in (result or {}).get("claims", [])
        if raw_field(item, service, mins, n)
    ]
    quotes = [
        item for item in predicted if x.anchor(text, item)[0] not in ("quote", "shape")
    ]
    diff, same = paired(service, mins, n)
    return (
        int(label),
        int(bool(predicted)),
        int(bool(quotes)),
        int(numbers(refs, service, mins, n)),
        int(numbers(base, service, mins, n)),
        *(
            len(lookup(items, ([page], set())))
            for page in (diff, same)
            for items in (base, refs)
        ),
        "",
        "",
    )


def joined(numbers):
    return "|".join(str(k) for k in sorted(numbers))


def measure(results):
    from scripts.window_count_claims import READINGS

    mapping = labels()
    archive = {name: hist for name, hist, _ in p.source.ordered()}
    if set(results) != set(mapping) | set(archive):
        raise ValueError("wrong cohort")
    yield HEAD
    for key, (slot, text, proof, result, usage) in results.items():
        states, refs = x.extract(text, result)
        total = sum(states.values()) - states["invalid"]
        found = total - states["shape"] - states["quote"]
        first = (
            slot,
            key,
            proof,
            *(usage.get(t, "") for t in ("tokens", "cached", "output", "seconds")),
            int(result is not None and not states["invalid"]),
            total,
            found,
            len(refs),
        )
        if key in mapping:
            yield (*first, *test_page(text, result, mapping[key]))
            continue
        history = archive[key]
        if text != history[-1]["content"]:
            raise ValueError("changed answer")
        context = p.pages(history[:-1])
        gold = {
            i
            for case, _, _, _, _, _, kind, i in READINGS
            if case == key and kind == "total"
        }
        rule = lookup(p.claims(text), context)
        model = lookup(refs, context)
        yield (
            *first,
            joined(gold),
            "",
            "",
            "",
            "",
            joined(rule),
            joined(model),
            "",
            "",
            joined(rule & gold),
            joined(model & gold),
        )


def emit(results):
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerows(measure(results))


def verify(folder=DOCS):
    """Recompute the independent cases using only tracked texts and readouts."""
    label = labels(folder)
    answers = json.loads(
        (folder / "WINDOW_TEXT_EXTRACTIONS.json").read_text(encoding="utf8")
    )
    with (folder / "WINDOW_TEXT_REVIEW.csv").open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    if (
        len(rows) != 60
        or len({r["case"] for r in rows}) != 60
        or {r["slot"] for r in rows} != {f"{i:02}" for i in range(1, 61)}
        or set(answers) != set(label)
    ):
        raise ValueError("different benchmark")
    tallies = {}
    for row in rows:
        key = row["case"]
        if key not in label:
            continue
        text, *_, expected = label[key]
        predicted = test_page(text, answers[key], label[key])
        if tuple(str(v) for v in predicted) != tuple(row[h] for h in HEAD[11:]):
            raise ValueError("score changed")
        tallies[key] = (
            expected,
            bool(predicted[5]),
            bool(predicted[6]),
            bool(predicted[7]),
            bool(predicted[8]),
        )
    if set(tallies) != set(label):
        raise ValueError("missing scores")
    return tallies


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        print("verified", len(verify()))
    else:
        emit(x.run(Path(sys.argv[1])))
