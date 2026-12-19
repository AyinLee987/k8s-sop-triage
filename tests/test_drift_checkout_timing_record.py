"""Check public transcription against each sealed phase, ignoring line-ending conventions."""

import hashlib
import json
from pathlib import Path

from scripts import checkout_timing_trial as trial
from triage import holmes_io

_PHASES = {
    "rows": "632e397db78904d326963b9bfea73659abb4b03ddd5e34d10342c3467f0fc0a7",
    "report": "decee07e9c00be0deda0fea4ff858825f9805f5cdaf38de1749f99f0241add73",
    "review": "9887952e15b0ce3d469ff4332535037e2db36784b529851c6b29ff091fe394d5",
}


def test_original_draft_outcomes_and_no_self_repair_denominator():
    replay = holmes_io.read_response(Path(__file__).parent / "fixtures" / "checkout_timing_responses.json")
    for phase, expected in _PHASES.items():
        line = json.dumps(replay[phase], separators=(",", ":"))
        assert expected in {
            hashlib.sha256((line + ending).encode()).hexdigest() for ending in ("", "\n", "\r\n")
        }
    summary = trial.score(replay)["counts"]
    assert summary["checked"] == summary["before_ok"] == summary["after_ok"] == 3
    assert summary["before_action_correct"] == summary["after_action_correct"] == 3
    assert summary["initial_errors"] == summary["regressed"] == summary["extra"] == 0
    assert all(r == {"first": [], "replace": [], "report": None} for r in replay["review"].values())
