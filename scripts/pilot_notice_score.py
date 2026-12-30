"""Compare sealed R303 warnings with an independent, receipt-only reference."""

from __future__ import annotations

from collections import Counter

from scripts import harness_session as h
from scripts import pilot_notice_freeze as seal
from scripts import pilot_tool_receipts as obs
from triage.redecision import require

DOC = seal.pilots.ROOT / "docs" / "PILOT_NOTICE_SCORE.json"
DIGEST = "928a703354bc9cee2033bcfb15115f183493ecc4d90b1a72a990bcd374bb79c9"


def first(rows, predicate):
    chosen = [r for r in rows if predicate(r)]
    if not chosen:
        return None
    t = min(r["turn"] for r in chosen)
    return {"turn": t, "ids": sorted(r["issued"] for r in chosen if r["turn"] == t)}


def position(notice):
    if notice["state"] != "first":
        return None
    return {
        "turn": notice["turn"],
        "ids": sorted({i["issued"] for i in notice["items"]}),
    }


def compare(candidate, reference):
    if not reference:
        return "no_reference" if candidate else "neither"
    if not candidate:
        return "miss"
    if candidate["turn"] != reference["turn"]:
        return "early" if candidate["turn"] < reference["turn"] else "late"
    a, b = set(candidate["ids"]), set(reference["ids"])
    if a == b:
        return "exact"
    return "partial" if a & b else "wrong_sibling"


def score(rows, notice):
    require(not any(r["outcome"] == "unresolved" for r in rows))
    reference = first(rows, lambda r: r["outcome"] in obs.REJECT)
    outer = first(rows, lambda r: r["status"] == "error")
    selected = position(notice)
    phase = notice.get("phase") if selected else notice["state"]
    choices = []
    if selected:
        for i in selected["ids"]:
            r = rows[i - 1]
            require(r["issued"] == i and r["turn"] == selected["turn"])
            choices.append(r["outcome"])
    return {
        "calls": len(rows),
        "events": [
            r
            for r in rows
            if r["outcome"] not in ("returned", "empty", "no_data")
            or r["link"] == "ambiguous"
        ],
        "reference": reference,
        "phase": phase,
        "alert": selected,
        "outcomes": choices,
        "match": compare(selected, reference),
        "outer": outer,
        "outer_match": compare(outer, reference),
    }


def recover():
    frozen = seal.verified()
    rows = {
        name: obs.audit(seal.messages(raw), raw["tool_calls"])
        for name, raw in seal.pilots.verified()
    }
    require(rows.keys() == frozen.keys())
    reports = {name: score(records, frozen[name]) for name, records in rows.items()}
    exact = {
        case.split("-")[0]
        for case, r in reports.items()
        if r["match"] == "exact" and r["phase"] == "draft"
    }
    return {
        "freeze": seal.DIGEST,
        "receipt_digest": h.digest(rows),
        "calls": sum(map(len, rows.values())),
        "outcomes": dict(
            sorted(
                Counter(
                    r["outcome"] for records in rows.values() for r in records
                ).items()
            )
        ),
        "links": dict(
            sorted(
                Counter(r["link"] for records in rows.values() for r in records).items()
            )
        ),
        "investigations": sum(r["reference"] is not None for r in reports.values()),
        "first_rejected_calls": sum(
            len(r["reference"]["ids"]) for r in reports.values() if r["reference"]
        ),
        "warning": dict(
            sorted(
                Counter(r["phase"] + "_" + r["match"] for r in reports.values()).items()
            )
        ),
        "draft_exact_cases": sorted(exact),
        "outer": dict(
            sorted(Counter(r["outer_match"] for r in reports.values()).items())
        ),
        "reports": reports,
    }


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST and result["freeze"] == seal.DIGEST)
    return result


if __name__ == "__main__":
    result = verified()
    require(h.digest(recover()) == DIGEST)
    print(h.encode({k: v for k, v in result.items() if k != "reports"}))
