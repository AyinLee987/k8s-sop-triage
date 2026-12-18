"""Rescore the first four synthetic interviewer packets using the frozen 0c693299 experiment."""

import hashlib
import json
from pathlib import Path

import drift_prompt_trial as study

from triage.holmes_io import parse_object


def test_both_arms_reached_the_ceiling_with_the_initial_material():
    archive = parse_object((Path(__file__).parent / "fixtures" / "drift_log_votes.json").read_bytes())
    assert archive["seed"] == 0x0C693299
    groups, key = study.packets(archive["seed"])
    assert [
        hashlib.sha256(json.dumps(group, ensure_ascii=False, indent=1).encode("utf8")).hexdigest()
        for group in groups.values()
    ] == archive["input_sha256"]
    assert len({t for g in groups.values() for t in g["cases"]}) == 24
    result = study.evaluate(key, archive["first"])
    full = {"position": 12, "action": 12, "finding": 12, "primary": 12, "strict": 12, "discarded": 0}
    assert result == {"scores": {"plain": full, "noted": full}, "gain": 0, "loss": 0, "advance": False}
