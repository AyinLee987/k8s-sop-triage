"""Make one self-contained, private incident review or verify its two-field decision.

Requires only Python's standard library. Input via --stdin is an object with
history, pending, prompt and compacted. Never publish a generated file.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from scripts import redecision as trial
from triage import holmes_io, incident_revision, trajectory
from triage.redecision import require

_TEMPLATE = Path(__file__).with_suffix(".html")
_LIMIT = 64 * 1024 * 1024


def _inputs(run, stream):
    if not run:
        data = stream.read(_LIMIT + 1)
        require(len(data) <= _LIMIT)
        inputs = holmes_io.parse_object(data.decode("utf8"))
        require(inputs.keys() == {"history", "pending", "prompt", "compacted"})
        require(holmes_io._same_json(inputs, inputs))
        return inputs
    require(run + ".json" in trial.trajectory_cost.FILES)
    for name, history, _ in trial.histories():
        if name == run:
            return {
                "history": history[:-1],
                "pending": {k: v for k, v in history[-1].items() if k != "token_count"},
                "prompt": history[1]["content"],
                "compacted": False,
            }
    raise ValueError("missing run")


def _display_fields(packet):
    # Keep the two explanations for comparison. Drop original object paths,
    # free-form evidence lists, model metadata and the remainder of the draft.
    return {
        "binding": packet["binding"],
        "measurement": packet["measurement"],
        "source": packet["frontend"]["source"],
        "elapsed": packet["frontend"]["request_ms"],
        "primary": [
            {"services": trajectory.services(v["object"]), "claim": v["cause"]}
            for v in packet["primary"]
        ],
        "secondary": {k: packet["secondary"][k] for k in ("cause", "explains")},
        "before": packet["explanation"],
        "after": packet["if_separate"],
    }


def render(packet):
    page = _TEMPLATE.read_text(encoding="utf8")
    require(page.count("<!--PRIVATE-->") == page.count("<!--HASH-->") == 1)
    require(page.count("<script>") == 1)
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    signature = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    # Script raw text is not HTML-entity decoded. Escape '<' as JSON so
    # even a malicious field cannot terminate the data element.
    data = json.dumps(_display_fields(packet), ensure_ascii=True, allow_nan=False)
    return (
        page.replace("<!--HASH-->", signature)
        .replace("<!--PRIVATE-->", data.replace("<", r"\u003c"))
        .encode("utf8")
    )


def _verify(inputs, packet, decision):
    require(decision.keys() == {"binding", "choice"})
    require(decision["binding"] == packet["binding"])
    require(decision["choice"] in ("keep", "uncertain", "separate"))
    proposal = incident_revision.preview(**inputs, response=decision)
    require((proposal is not None) == (decision["choice"] == "separate"))
    return {
        **decision,
        "state": "review_only" if proposal else "unchanged",
        "summary": proposal.summary if proposal else None,
        "proposal": proposal.report if proposal else None,
        "separated": proposal.separated if proposal else None,
    }


def build(inputs, out, *, decision=None):
    require(out.suffix.lower() == (".json" if decision else ".html"))
    packet = incident_revision.prepare(**inputs)
    if packet is None:
        require(decision is None)
        return {"state": "no_review", "written": False}
    if decision is None:
        body = render(packet)
        state = "ready"
    else:
        result = _verify(inputs, packet, trial._read(decision))
        body = incident_revision.encode(result)
        state = result["state"]
    out.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(
        os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as handle:
        handle.write(body)
    return {"state": state, "written": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run", help="one stored learning run, for example FL09-r2")
    group.add_argument("--stdin", action="store_true", help="one private UTF-8 object")
    parser.add_argument("--out", type=Path, required=True, help="new private file")
    parser.add_argument("--decision", type=Path, help="verify a downloaded decision")
    args = parser.parse_args(argv)
    try:
        inputs = _inputs(args.run, sys.stdin.buffer if args.stdin else None)
        summary = build(inputs, args.out, decision=args.decision)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(
            2,
            "Could not verify the review. Check the input and use a new output path.\n",
        )
    print(json.dumps(summary, allow_nan=False))


if __name__ == "__main__":
    main()
