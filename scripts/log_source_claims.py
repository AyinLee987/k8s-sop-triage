"""Count auditable literal log labels and visible author messages in the original FL traces."""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from scripts.harness_session import digest, safe
from scripts.p0_step_trial import seal
from scripts.redecision import histories
from triage import holmes_io, log_preview, log_stages, tool_evidence

HIT = re.compile(
    "不一致|不匹配|不符|不同|冲突|矛盾|错位|串了|mismatch|different", re.IGNORECASE
)
LOG = "fetch_pod_logs"
SEED = 2026122842


def ordered():
    rows = list(histories())
    if len(rows) != 24 or len({case for case, _, _ in rows}) != 24:
        raise ValueError("different learning cohort")
    random.Random(SEED).shuffle(rows)
    return rows


def prose(history):
    turns = [m for m in history if m["role"] == "assistant"]
    if turns[-1] is not history[-1] or turns[-1].get("tool_calls"):
        raise ValueError("unexpected final role")
    return {
        str(i): m["content"]
        for i, m in enumerate(turns, 1)
        if (m.get("content") or "").strip()
    }


def pack(path, audit=False):
    if not audit:
        path.mkdir(parents=True, exist_ok=True)
    rows = ordered()
    for i, (_, h, _) in enumerate(rows, 1):
        lines = prose(h)
        for text in lines.values():
            safe(text)
        seal(path / f"paper-{i:02}.json", lines, audit)


FIELDS = ("pod_name", "namespace")
DECLARATION = re.compile(r"^\s*[-*]?\s*(?:pods?|namespaces?)\s*:", re.IGNORECASE)
STATES = ("equal", "different", "unresolved", "failed")


def labels(page):
    """Two explicit lines in one unambiguous metadata block; no bare-log inference."""
    text, footer = log_preview.split_output(page)
    if (
        not footer
        or "LOG QUERY METADATA" in text
        or any(DECLARATION.match(t) for t in text.splitlines())
    ):
        return None
    pairs = [line for line in footer.splitlines() if DECLARATION.match(line)]
    if len(pairs) != 2:
        return None
    found = []
    for title, line in zip(("Pod", "Namespace"), pairs, strict=True):
        match = re.fullmatch(rf"- {title}: ([a-z0-9][a-z0-9.-]*)", line)
        if not match:
            return None
        found.append(match[1])
    return tuple(found)


def compare(call, reply):
    """Use only the visible request and the matching response, not the archived tool output."""
    if reply is None:
        return "failed"
    if not log_stages.reply_ok(reply):
        return "failed"
    fn = call["function"]
    if (
        fn["name"] != LOG
        or reply.get("role") != "tool"
        or reply.get("name") not in (None, LOG)
        or call["id"] != reply.get("tool_call_id")
    ):
        return "unresolved"
    text = reply.get("content")
    if type(text) is not str or not text.startswith(tool_evidence._ECHO):
        return "unresolved"
    try:
        sent = holmes_io.parse_object(fn["arguments"])
        start = len(tool_evidence._ECHO)
        _, stop = json.JSONDecoder().raw_decode(text, start)
        echo = holmes_io.parse_object(text[start:stop])
    except (KeyError, TypeError, ValueError, RecursionError):
        return "unresolved"
    problem, body = tool_evidence.unpack(text, echo, call["id"], LOG, require_echo=True)
    if problem:
        return "unresolved"
    footer = labels(body)
    if not footer or not all(
        type(obj.get(k)) is str and obj[k] for k in FIELDS for obj in (sent, echo)
    ):
        return "unresolved"
    sources = [tuple(obj[k] for k in FIELDS) for obj in (sent, echo)]
    if not sources[0] == sources[1] == footer:
        return "different"
    if not tool_evidence.parameters_match(LOG, sent, echo):
        return "unresolved"
    return "equal"


def reconcile(code, archived, response):
    """Account separately for tool errors absent from the outer message status."""
    if archived is None or archived.get("tool_name") != LOG:
        raise ValueError("unlinked archive")
    saved = archived.get("result", {})
    if saved.get("status") == "error":
        error = saved.get("error")
        if (
            code in {"unresolved", "failed"}
            and isinstance(error, str)
            and error
            and response["content"].strip().endswith("}" + error + ":")
        ):
            return "failed"
        return "unresolved"
    if saved.get("status") not in ("success", "no_data"):
        return "unresolved"
    return code


def receipts(history, archive=None):
    saved = {a["tool_call_id"]: a for a in archive or []}
    if archive is not None and len(saved) != len(archive):
        raise ValueError("ambiguous archive")
    pending = {}
    turn = 0
    watched = {}
    for m in history:
        if m["role"] == "assistant":
            turn += 1
            for req in m.get("tool_calls") or []:
                key = req["id"]
                if not key or key in pending:
                    raise ValueError("ambiguous request")
                pending[key] = req
                if req["function"]["name"] == LOG:
                    watched[key] = (turn, None, "failed")
        elif m["role"] == "tool":
            key = m["tool_call_id"]
            if pending.get(key) is None:
                raise ValueError("duplicate or orphan response")
            if key in watched:
                code = compare(pending[key], m)
                if archive is not None:
                    code = reconcile(code, saved.get(key), m)
                watched[key] = (watched[key][0], turn + 1, code)
            pending[key] = None
    return list(watched.values())


def ratings(root):
    pack(root, True)
    decisions = {}
    for start, tag in ((1, "A"), (13, "B")):
        with (root / f"read{tag}.csv").open(encoding="utf-8-sig", newline="") as stream:
            lines = list(csv.reader(stream))
        if len(lines) != 12:
            raise ValueError("incomplete reading")
        for expected, (slot, claims, unsure, note) in enumerate(lines, start):
            if int(slot) != expected or not note.strip():
                raise ValueError("missing review")

            def turns(value):
                if value == "-":
                    return set()
                return {int(v) for v in value.split("|")}

            decisions[expected] = turns(claims), turns(unsure)
    return decisions


def results(root):
    votes = ratings(root)
    for i, (case, h, archive) in enumerate(ordered(), 1):
        text = prose(h)
        turns = sum(m["role"] == "assistant" for m in h)
        found = {int(t) for t, s in text.items() if HIT.search(s)}
        claims, unsure = votes[i]
        if claims & unsure or not (claims | unsure) <= set(map(int, text)):
            raise ValueError("invalid review turn")
        pages = receipts(h, archive)
        first = min(
            (at for _, at, state in pages if state == "equal"), default=turns + 1
        )
        counts = Counter(s for _, _, s in pages)
        if set(counts) - set(STATES):
            raise ValueError("invalid label")
        yield {
            "paper": i,
            "case": case,
            "turns": turns,
            "visible": len(text),
            "final": int(str(turns) in text),
            "interim_after_page": sum(first <= int(t) < turns for t in text),
            "terms": sum(len(HIT.findall(s)) for s in text.values()),
            "matches": len(found),
            "claims": len(claims),
            "uncertain": len(unsure),
            "matched_claims": len(found & claims),
            "log_calls": len(pages),
            **{k: counts[k] for k in STATES},
            "available_before_final": sum(
                state == "equal" and at is not None and at < turns
                for _, at, state in pages
            ),
            "prose_hash": digest(text),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "root",
        type=Path,
        help="private folder for the blinded text and the two sets of readings",
    )
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="write blinded texts locally before manual review",
    )
    args = parser.parse_args()
    if args.prepare:
        if args.root.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
            parser.error("store private texts outside the repository")
        pack(args.root)
        return
    rows = list(results(args.root))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
