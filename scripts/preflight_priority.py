"""R305. Flag original calls from draft prefixes. No access to the independent result labels."""

from __future__ import annotations

from scripts import harness_session as h
from scripts import pilot_batch_choices as batch
from scripts import pilot_notice_freeze as seal
from scripts import redecision
from triage import decision_drift
from triage.redecision import require

DOC = seal.pilots.ROOT / "docs" / "PREFLIGHT_PRIORITY.json"
DIGEST = "496d11485f899567bcdf805ca4d62fb941e9477cc9f7a0d2b9a1ee2cb36bf12d"
HARD = frozenset(
    {
        "literal_log_time",
        "invalid_arguments",
        "invalid_column_path",
        "invalid_field_selector",
    }
)


def first_explicit(history):
    for i, msg in enumerate(history):
        if msg["role"] == "assistant" and msg.get("tool_calls"):
            step = decision_drift.pending(history[: i + 1], compacted=False)
            require(step is not None)
            ids = sorted(
                {
                    a["issued"]
                    for a in decision_drift.actions(step)
                    if a["issued"] is not None
                    and a["turn"] == step["turn"]
                    and a["kind"] in HARD
                }
            )
            if ids:
                return ids
    return []


def inputs():
    yield "pilot", seal.pilots.verified()
    yield "learn", redecision._records()


def marks(history):
    notice = seal.predict(history)
    require(notice["state"] in ("quiet", "first"))
    return {**batch.choices(history, notice), "explicit": first_explicit(history)}


def freeze():
    cohorts = {}
    for group, items in inputs():
        cohorts[group] = {case: marks(seal.messages(raw)) for case, raw in items}
    require(len(cohorts["learn"]) == 24 and len(cohorts["pilot"]) == 18)
    require(not cohorts["learn"].keys() & cohorts["pilot"].keys())
    return {
        "pilot_manifest": seal.pilots.MANIFEST,
        "learn_manifest": redecision._MANIFEST,
        "cohorts": cohorts,
    }


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST)
    require(
        result["learn_manifest"] == redecision._MANIFEST
        and result["pilot_manifest"] == seal.pilots.MANIFEST
    )
    return result["cohorts"]


if __name__ == "__main__":
    require(h.digest(freeze()) == DIGEST)
    print({k: len(v) for k, v in verified().items()})
