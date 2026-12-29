"""R228. Local, blinded terminal prose. No prompts, tool text, scores or hidden traces."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from random import Random

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cfs_pilot_visibility as pilot
from scripts import harness_session as h
from scripts import monitor_first_gap as gap
from scripts import scope_claim_timeline as historical

need = gap.need
MANIFEST = "625b8ec2400a087e15082dd0c2d90d70bddf497d33c27f729b269edd1bc1005c"

MASK = re.compile(
    r"https?://[A-Za-z0-9./_?:%&=\-]+|[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}|"
    r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b|"
    r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b|"
    r"\b[a-f0-9]{16,}\b|\b(?:sop-copy|sop-lab|lab-check)[a-z0-9._-]*|"
    r"\bF[TLV][0-9]{2}(?:-r[0-9])?\b|(?<=-)[a-z0-9]{8,11}-[a-z0-9]{5}\b",
    flags=re.IGNORECASE | re.ASCII,
)


def redact(text):
    aliases = {}

    def token(m):
        return aliases.setdefault(m[0], f"[ID{len(aliases) + 1}]")

    result = MASK.sub(token, text)
    h.safe(result)
    return (
        "\n".join(f"{i:03} {line}" for i, line in enumerate(result.splitlines(), 1))
        + "\n"
    )


def corpus():
    docs = {}
    for name, data in pilot.verified():
        msg = pilot.holmes_io.evidence_history(data)[-1]
        if (
            msg["role"] != "assistant"
            or msg.get("tool_calls")
            or not msg["content"].strip()
        ):
            raise ValueError("no public terminal report")
        docs[name] = redact(msg["content"])
    need(h.digest(docs) == MANIFEST)
    return docs


def mapping(docs, arm):
    if arm not in ("A", "B"):
        raise ValueError("invalid panel")
    names = sorted(docs)
    Random("pilot-terminal-228-" + arm).shuffle(names)
    return {f"{arm}{i:02}": name for i, name in enumerate(names, 1)}


def write(base):
    docs = corpus()
    base.mkdir()
    for arm in ("A", "B"):
        folder = base / arm
        folder.mkdir()
        for key, name in mapping(docs, arm).items():
            with (folder / (key + ".txt")).open(
                "x", encoding="utf8", newline="\n"
            ) as out:
                out.write(docs[name])


def validate(text, row):
    """References must match their own numbered line, not just the same document."""
    grade = row["grade"]
    refs = row["refs"]
    need(grade in {"D", "B", "P", "O", "U"} and type(refs) is list)
    need(type(row["reason"]) is str and row["reason"].strip())
    need(grade in {"U", "O"} or refs)
    lines = text.splitlines()
    positions = []
    for ref in refs:
        pos, quote = ref["line"], ref["quote"]
        need(type(pos) is int and 1 <= pos <= len(lines))
        need(type(quote) is str and quote.strip())
        target = lines[pos - 1]
        need(target.startswith(f"{pos:03} ") and quote in target[4:])
        positions.append(pos)
    return [grade, positions]


def panel(base, docs, arm):
    folder = base / arm
    rows = [
        json.loads(s)
        for s in (folder / "ratings.jsonl").read_text(encoding="utf-8-sig").splitlines()
        if s.strip()
    ]
    blocked = mapping(docs, arm)
    need(len(rows) == len(blocked) and {r["id"] for r in rows} == blocked.keys())
    out = {}
    for r in rows:
        tag = r["id"]
        name = blocked[tag]
        text = (folder / (tag + ".txt")).read_text(encoding="utf8")
        need(text == docs[name])
        out[name] = validate(text, r)
    return out


def audit(base):
    docs = corpus()
    left, right = (panel(base, docs, arm) for arm in "AB")
    out = {}
    for name, src in pilot.verified():
        history = pilot.holmes_io.evidence_history(src)
        last = historical.timeline(history)["decisions"][-1]
        out[name] = {
            "turn": last["turn"],
            "minimum": last["minimum"],
            "A": left[name],
            "B": right[name],
        }
    baseline = {}
    for name, item in historical.collect():
        end = item["decisions"][-1]
        baseline[name] = {
            "turn": end["turn"],
            "minimum": end["minimum"],
            "claim": item.get("numeric_check"),
        }
    return {"formal": baseline, "pilot": out}


if __name__ == "__main__":
    need(len(sys.argv) == 3)
    base = Path(sys.argv[2])
    if sys.argv[1] == "--prepare":
        write(base)
    else:
        need(sys.argv[1] == "--verify")
        data = audit(base)
        recorded = h.get(gap.trial.ROOT / "MONITOR_CLAIMS.json")
        need(data == {k: recorded[k] for k in ("formal", "pilot")})
        print(h.digest(data))
