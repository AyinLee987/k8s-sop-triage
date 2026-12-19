"""Replay public responses without treating a later observation as a correction."""

import json
from collections import Counter
from pathlib import Path

from pod_reference_handoff import GROUPS, audit


def test_first_answers_and_unprompted_scheduling_have_no_initial_errors():
    raw = json.loads(
        (Path(__file__).parent / "fixtures" / "pod_reference_authors.json").read_text(encoding="utf8")
    )
    assert tuple(raw) == sum(GROUPS, ())
    reports = {k: audit(k, answers) for k, answers in raw.items()}
    assert len(reports) == 6 and all(r["state"] == "checked" and all(r["fields"]) for r in reports.values())
    assert all(r["first"] is None and r["review"] for r in reports.values())
    for n in (1, 2):
        assert {raw[k][n]["action"] for k in ("P1", "P2", "P3")} == {"request"}
        assert {raw[k][n]["action"] for k in ("E1", "E2", "E3")} == {"release"}
    assert Counter(r[3]["action"] for k, r in raw.items() if k.startswith("P")) == {"stop": 2, "release": 1}
    assert all(r[3]["action"] == "release" for k, r in raw.items() if k.startswith("E"))
