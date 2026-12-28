"""Read all numbers on the alert surface before looking up any CFS rows."""

import csv
import random
import re
import sys
from pathlib import Path

from scripts import contrary_claims as claims
from scripts import contrary_display as display
from scripts import harness_session as h
from scripts import interface_tables as t
from scripts.log_source_claims import ordered

PCT = re.compile(r"(?:(\d+(?:\.\d+)?)\s*[-–—~～至]\s*)?(\d+(?:\.\d+)?)\s*[%％]")


def extract(text):
    return [
        {"id": i, "raw": m[0], "at": m.start()}
        for i, m in enumerate(PCT.finditer(text), 1)
    ]


def materials():
    original, _ = claims.corpus()
    archive = {k: hist for k, hist, _ in ordered()}
    blocks = {}
    for key, body in sorted(original.items()):
        if body != archive[key][-1]["content"]:
            raise ValueError("different report")
        raw = display.display(body, display.receiver.parse_answer(body, strict=True))
        main, _, short = raw.partition("一句话：")
        if short:
            blocks[key, "summary"] = short
        blocks[key, "body"] = main.strip()
    return archive, blocks


def packet(blocks, reader):
    keys = sorted(blocks)
    random.Random(2026123112 + "ab".index(reader)).shuffle(keys)
    return [
        (key, {"id": f"{i:02}", "text": blocks[key], "numbers": extract(blocks[key])})
        for i, key in enumerate(keys, 1)
    ]


def pack(folder, blocks):
    for reader in "ab":
        path = folder / reader
        path.mkdir(parents=True)
        h.put(path / "texts.json", [item for _, item in packet(blocks, reader)])


def read(folder, blocks, reader):
    path = folder / reader
    source = packet(blocks, reader)
    if h.get(path / "texts.json") != [item for _, item in source]:
        raise ValueError("different readings")
    answers = h.get(path / "votes.json")
    ids = {
        (item["id"], n["id"]): (*k, n["id"])
        for k, item in source
        for n in item["numbers"]
    }
    if set(answers) != {"numbers", "missed"} or answers["missed"] != []:
        raise ValueError("additional spans require separate review")
    result = {}
    for tag, i, service, kind, owner, span, effect, why in answers["numbers"]:
        if (
            type(i) is not int
            or (tag, i) not in ids
            or not isinstance(why, str)
            or not why.strip()
            or (kind == "n" and (service, owner, span, effect) != ("-", "-", "-", "-"))
            or (
                kind != "n"
                and (
                    service not in t.SERVICES | {"?"}
                    or kind not in set("pldt")
                    or owner not in set("scu")
                    or span not in set("wba")
                    or effect not in set("ceh")
                )
            )
        ):
            raise ValueError(f"invalid classification {tag}, {i}")
        result[ids.pop((tag, i))] = service, kind, owner, span, effect
    if ids:
        raise ValueError("missing readings")
    return result


WINDOW = re.compile(r"(\d+)%（(\d+)/(\d+)）")
SINGLE = re.compile(r"(\d+)%")


def counters(history):
    t.observations(history)
    rows = []
    for pos, cmd, reply in t.tool_coach._arrivals(history, latest_only=False):
        if cmd["function"]["name"] != t.TOOL:
            continue
        params = t.parse_object(cmd["function"]["arguments"])
        issue, body = t.tool_evidence.unpack(
            reply["content"], params, cmd["id"], t.TOOL, require_echo=True
        )
        if issue:
            raise ValueError("unlinked tool page")
        for line in body.strip().splitlines()[4:-1]:
            parts = [x.strip() for x in line.split("|")]
            obj = parts[1]
            service = obj.rsplit("-", 2)[0]
            for span, cell, rx in [("w", parts[5], WINDOW), ("b", parts[6], SINGLE)]:
                if cell == "-":
                    continue
                hit = rx.fullmatch(cell)
                if not hit:
                    raise ValueError("unknown CPU value")
                pct = int(hit[1])
                fraction = ""
                if span == "w":
                    n, k = int(hit[2]), int(hit[3])
                    if not (0 <= n <= k and k > 0 and round(100 * n / k) == pct):
                        raise ValueError("inconsistent CPU value")
                    fraction = f"{n}/{k}"
                rows.append((pct, service, obj, span, pos["issued"], fraction))
    return rows


# Manually checked local evidence locations. A line must mention the same service
# and the exact displayed fraction. This is a recall audit, not a proposed linker.
LINES = {
    ("FL04-r2", "frontend"): 53,
    ("FL04-r2", "cartservice"): 114,
    ("FL04-r3", "checkoutservice"): 51,
    ("FL05-r1", "currencyservice"): 42,
    ("FL05-r1", "promo-feed-sync"): 42,
    ("FL05-r2", "currencyservice"): 34,
    ("FL06-r2", "currencyservice"): 44,
    ("FL09-r2", "promo-feed-sync"): 45,
    ("FL09-r3", "promo-feed-sync"): 44,
}


def match(case, pct, service, owner, span, history, text, table):
    same = [r for r in table if r[0] == pct]
    obj = [r for r in same if r[1] == service and (span == "a" or r[3] == span)]
    number = LINES.get((case, service))
    candidates = []
    if number:
        line = history[-1]["content"].splitlines()[number - 1]
        for _, _, pod, scope, slot, value in obj:
            if (
                scope == "w"
                and service in line
                and re.search(r"(?<!\d)" + re.escape(value) + r"(?!\d)", line)
                and (pod in text or len({r[2] for r in table if r[1] == service}) == 1)
            ):
                candidates.append((slot, value))
    support = len(candidates) == 1 and owner == "s"
    return (
        len(same),
        len(obj),
        len(candidates),
        number if candidates else "",
        candidates[0][0] if len(candidates) == 1 else "",
        candidates[0][1] if len(candidates) == 1 else "",
        int(support),
    )


HEAD = (
    "case",
    "block",
    "tag",
    "offset",
    "value",
    "service",
    "kind",
    "owner",
    "scope",
    "decision_a",
    "decision_b",
    "raw_hits",
    "scoped_hits",
    "fraction_hits",
    "line",
    "call",
    "fraction",
    "same_level",
)


def rows(folder, archive, blocks):
    a, b = (read(folder, blocks, r) for r in "ab")
    yield HEAD
    for case, history in sorted(archive.items()):
        if (case, "body") not in blocks:
            yield (case, "unparsed", *([""] * (len(HEAD) - 2)))
            continue
        table = counters(history)
        found = False
        for section in ("body", "summary"):
            text = blocks.get((case, section), "")
            for item in extract(text):
                found = True
                key = case, section, item["id"]
                x, y = a[key], b[key]
                if x[:4] != y[:4]:
                    raise ValueError("source classification disagreement")
                svc, kind, owner, span = x[:4]
                first = (case, section, item["id"], item["at"])
                if kind == "n":
                    yield (*first, item["raw"], *x, y[-1], *([""] * 7))
                    continue
                for value in PCT.fullmatch(item["raw"]).groups():
                    if value is None:
                        continue
                    yield (
                        *first,
                        value,
                        *x,
                        y[-1],
                        *match(
                            case, int(value), svc, owner, span, history, text, table
                        ),
                    )
        if not found:
            yield (case, "no_percent", *([""] * (len(HEAD) - 2)))


if __name__ == "__main__":
    target = Path(sys.argv[1])
    archive, blocks = materials()
    if sys.argv[2:] == ["--prepare"]:
        pack(target, blocks)
    else:
        csv.writer(sys.stdout, lineterminator="\n").writerows(
            rows(target, archive, blocks)
        )
