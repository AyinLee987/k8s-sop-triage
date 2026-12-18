"""Hold the evidence and an independent initial diagnosis fixed for two separate reviewers."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision as trial
from triage import (
    decision_scope,
    holmes_io,
    incident_scope,
    monitor_log_scope,
    redecision,
    symptom_scope,
)
from triage import redecision_grades as blind
from triage.redecision import digest, require


def _sample():
    selected = {}
    for case, history, _ in trial.histories():
        require(
            history[-1]["role"] == "assistant" and not history[-1].get("tool_calls")
        )
        prefix = history[:-1]
        stats = monitor_log_scope._summary(prefix)
        if (
            symptom_scope._slow_complaint({"messages": prefix})
            and stats
            and stats["card_refusals"] > 0
            and stats["slow_without_http_5xx_min"] > 0
            and stats["slow_checkout_not_failed_min"] > 0
            and any(
                row["kind"] == "card_rejection"
                for row in decision_scope._observations(prefix)
            )
        ):
            selected[case] = (redecision.evidence(prefix), prefix)
    require(len(selected) == 3)
    return selected


def _assign(folder, jobs):
    secrets.SystemRandom().shuffle(jobs)
    folder.mkdir(mode=0o700, exist_ok=False)
    plan = {}
    for case, role, packet in jobs:
        ticket = secrets.token_hex(8)
        sub = folder / ticket
        sub.mkdir(mode=0o700)
        trial._write(sub / "packet.json", packet)
        plan[ticket] = {"case": case, "role": role, "digest": digest(packet)}
    trial._write(folder / "private.json", plan)
    return {"tickets": list(plan), "binding": digest(plan)}


def drafts(folder):
    return _assign(
        folder, [(case, "draft", packet) for case, (packet, _) in _sample().items()]
    )


def _read_group(folder, binding, expected):
    require(
        not folder.is_symlink() and not getattr(folder, "is_junction", lambda: False)()
    )
    plan = trial._read(folder / "private.json")
    require(digest(plan) == binding and len(plan) == len(expected))
    answers = {}
    for ticket, row in plan.items():
        require(len(ticket) == 16 and all(c in "0123456789abcdef" for c in ticket))
        slot = (row["case"], row["role"])
        require(slot in expected and slot not in answers)
        path = folder / ticket
        require(
            not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()
        )
        packet = trial._read(path / "packet.json")
        require(
            row["digest"] == digest(packet)
            and holmes_io._same_json(packet, expected[slot])
        )
        answers[slot] = blind._answer(trial._read(path / "answer.json"))
    return answers


def _materials(initial, binding):
    cases = _sample()
    originals = _read_group(
        initial, binding, {(k, "draft"): v[0] for k, v in cases.items()}
    )
    packets = {}
    for case, (packet, prefix) in cases.items():
        # Measure the rule on tool evidence, independently of what the draft says.
        note = incident_scope.review(prefix, compacted=False)
        require(note and note["through_turn"] == packet["events"][-1]["turn"])
        for arm in ("plain", "coached"):
            packets[case, arm] = {
                **packet,
                "draft": originals[case, "draft"],
                "review": [note["advice"]] if arm == "coached" else [],
            }
    return packets


def reviews(initial, binding, folder):
    packets = _materials(initial, binding)
    return _assign(
        folder, [(case, arm, packet) for (case, arm), packet in packets.items()]
    )


def collect(initial, binding, folder, review_binding):
    packets = _materials(initial, binding)
    answers = _read_group(folder, review_binding, packets)
    pairs = []
    for case, arm in packets:
        if arm != "plain":
            continue
        sid, rep = case.split("-r")
        packet = packets[case, arm]
        pairs.append(
            {
                "sid": sid,
                "repeat": int(rep),
                "prefix": digest({k: packet[k] for k in ("question", "events")}),
                "draft": packet["draft"],
                "plain": answers[case, "plain"],
                "coached": answers[case, "coached"],
            }
        )
    return pairs


def mark(pairs, folder, grades=None):
    if grades is None:
        sheet, key = blind.prepare(pairs, seed=secrets.randbits(128))
        folder.mkdir(mode=0o700, exist_ok=False)
        trial._write(folder / "key.json", key)
        trial._write(folder / "sheet.json", sheet)
        return {
            "packet_id": sheet["packet_id"],
            "distinct_answers": len(sheet["answers"]),
        }
    return verified_score(pairs, folder, grades)[0]


def verified_score(pairs, folder, grades):
    """Return the private mapping with the score, without re-opening the key."""
    private = trial._read(folder / "key.json")
    sheet, key = blind.prepare(pairs, seed=private["seed"])
    require(
        holmes_io._same_json(key, private)
        and holmes_io._same_json(sheet, trial._read(folder / "sheet.json"))
    )
    return blind.score(sheet, key, grades), key


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("initial", type=Path)
    parser.add_argument("--binding")
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--review-binding")
    parser.add_argument("--marking", type=Path)
    parser.add_argument("--grades", type=Path)
    args = parser.parse_args()
    try:
        require(bool(args.binding) == bool(args.reviews))
        require(bool(args.review_binding) == bool(args.marking))
        require(not args.grades or args.marking)
        require(not args.marking or args.reviews)
        if not args.reviews:
            result = drafts(args.initial)
        elif not args.marking:
            result = reviews(args.initial, args.binding, args.reviews)
        else:
            pairs = collect(
                args.initial, args.binding, args.reviews, args.review_binding
            )
            result = mark(
                pairs, args.marking, trial._read(args.grades) if args.grades else None
            )
    except (
        ValueError,
        KeyError,
        OSError,
        TypeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Could not verify the complete incident review.\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
