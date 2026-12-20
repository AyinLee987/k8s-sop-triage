"""Verify local line references against both original bodies and the next model input."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import cart_read_provenance as study
from triage import cart_read_pair, drift_prompt, holmes_io, log_preview, tool_evidence
from triage.redecision import require

lab = study.lab
Pair, Read = lab.Pair, lab.Read
# One-based body ordinals, counting non-target rows. None means withhold the entire map.
EXPECTED = {
    "stable": ((), (1,)),
    "replaced": None,
    "noise": ((), (1,)),
    "displaced": None,
    "changed_status": None,
    "moved_clock": None,
    "outside": None,
    "previous_now": ((), (1,)),
    "previous_failed": None,
    "partial": ((), (1,)),
    "mixed": ((), (1,)),
    "same_twice": ((1,), ()),
    "split_duplicate": ((1,), ()),
    "both_copies": None,
    "complement": ((1,), (1,)),
    "repeat_visible": ((1,), ()),
    "expanded": ((1,), ()),
    "already": ((1,), ()),
    "no_original": None,
}


def cases():
    require(lab.CASES.keys() == EXPECTED.keys())
    for key, pair in lab.CASES.items():
        yield key, pair, EXPECTED[key]
    for name, twins in study.TWINS.items():
        for i, trial in enumerate(twins):
            yield f"twin_{name}_{i}", trial.pair(), ((), (trial.row,))
    # First body also has an early record because the tool truncates fractional seconds.
    yield "early", Pair(Read("ja", "ja"), Read("a", "a"), (0, 0, 0)), ((2,), ())
    yield "clock", Pair(lab.hidden("a"), Read("jat", "jat"), (1, 0, 0)), ((), (2,))
    yield "get", Pair(lab.hidden("d"), Read("nd", "nd", include_get=True), (1, 0, 0)), ((), (2,))
    yield "failed", Pair(lab.hidden("a"), Read("a", "a", previous=None), (1, 0, 0)), ((), (1,))
    yield "duplicates", Pair(lab.hidden("aa"), Read("aa", "aa"), (2, 0, 0)), ((), (1, 2))
    yield "surplus", Pair(lab.hidden("a"), Read("aa", "aa"), (1, 0, 0)), None
    yield "thirteen", Pair(lab.hidden("a" * 13), Read("a" * 13, "a" * 13), (13, 0, 0)), None


def distribution(bodies, refs):
    """Deterministic baseline using only referenced rows in visible bodies."""
    counts = Counter()
    for key, body in zip(("first", "second"), bodies, strict=True):
        lines = body.splitlines()
        for pos in refs[key]:
            require(type(pos) is int and 1 <= pos <= len(lines))
            row = holmes_io.parse_object(lines[pos - 1])
            require(row["http.req.method"] == "POST" and row["http.req.path"] == "/cart")
            counts[row["http.resp.status"]] += 1
    return counts


def dispatch(source, case, expected):
    h, bodies = [], []
    with cart_read_pair.Followup(cite=True) as owner:
        for index, spec in enumerate((case.first, case.second), 1):
            out = study.capture.ask(lab.harness(source, spec), owner, spec, index, history=h)
            lab.validate(spec, out)
            h.append(out.message)
            body, footer = log_preview.split_output(out.call.result.data)
            require(footer)
            bodies.append(body)
            info = owner.accept(h, out.call, out.receipt, compacted=False)
    require(info and tuple(info[k] for k in ("gained", "not_shown", "not_matched")) == case.gap)
    refs = info.get("references")
    if expected is None:
        require(refs is None)
        return info, None
    require(refs == {"first": list(expected[0]), "second": list(expected[1])})
    result = distribution(bodies, refs)
    # Independent status oracle over fixture contents in the requested interval.
    a, b = case.first, case.second
    visible = lab._keys(a.inputs()) & (lab._keys(a.displayed) | lab._keys(b.displayed))
    truth = Counter(json.loads(text)["http.resp.status"] for _, text in visible.elements())
    require(result == truth and result.total() == info["initial"] + info["gained"])
    return info, result


def from_input(history, note, refs):
    # Resolve exactly what the completion received, including the first body line
    # immediately following the metadata object without an extra line break.
    require(len(history) == 4)
    bodies = []
    for i in (0, 2):
        (item,) = history[i]["tool_calls"]
        row = history[i + 1]
        require(row["tool_call_id"] == item["id"] and row["name"] == item["function"]["name"])
        text = row["content"]
        if i:
            require(text.endswith(note))
            text = text.removesuffix(note)
        params = holmes_io.parse_object(item["function"]["arguments"])
        issue, data = tool_evidence.unpack(text, params, item["id"], row["name"], require_echo=True)
        require(not issue)
        body, footer = log_preview.split_output(data)
        require(footer)
        bodies.append(body)
    return distribution(bodies, refs)


def compare(source, program, case, info, answer=None, *, mode="normal"):
    def drive(flag):
        with cart_read_pair.Followup(cite=flag) as owner:
            return study.stream.drive(source, program, case, owner, mode)

    before, after = drive(False), drive(True)
    require(json.dumps(before.results) == json.dumps(after.results))
    for field in ("history", "counted", "outputs", "reads"):
        require(holmes_io._same_json(getattr(before, field), getattr(after, field)))
    if mode != "normal":
        require(before.inputs == after.inputs)
        return 0
    require(before.inputs[:-1] == after.inputs[:-1])
    old, new = before.inputs[-1], after.inputs[-1]
    require(old[:-1] == new[:-1])
    old_note = cart_read_pair._notice({k: v for k, v in info.items() if k != "references"})
    note = cart_read_pair._notice(info)
    require(old[-1]["content"].endswith(old_note))
    require(new[-1] == {**old[-1], "content": old[-1]["content"].removesuffix(old_note) + note})
    require(note.count(drift_prompt._CART_FOLLOWUP) == 1 and len(note.encode()) <= 1024)
    require(all(w not in note for w in ("frontend", "one", "two", "read-", "302", "500", "503", "404")))
    require(("正文第" in note) == ("references" in info))
    if answer is not None:
        require(from_input(new, note, info["references"]) == answer)
    return len(note.encode())


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in study.stream.loop._VERSIONS.items()))
    program = study.stream.loop._compile(source, False)
    stats = Counter()
    for name, case, expected in cases():
        info, answer = dispatch(source, case, expected)
        size = compare(source, program, case, info, answer)
        stats["max_bytes"] = max(stats["max_bytes"], size)
        stats["investigations"] += 1
        if answer is not None:
            stats["referenced"] += 1
            stats["verified_lines"] += answer.total()
        elif info["initial"] + info["gained"]:
            stats["withheld_ambiguous_or_long"] += 1
        else:
            stats["no_verified_lines"] += 1
        if name.startswith("twin_"):
            require(answer == {lab.EVENTS[case.first.current][2]: 1})
            stats["twin_status_correct"] += 1
    for mode in ("compact0", "compact1", "compact2", "replace1", "replace2"):
        require(compare(source, program, lab.CASES["stable"], None, mode=mode) == 0)
        stats["disabled_controls"] += 1
    return dict(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
