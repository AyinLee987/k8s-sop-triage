"""The four re-readings differ only in specified table cells or one metric definition."""

from collections import Counter

import pytest

from scripts import nic_ablation as q


def test_fixed_schedule_and_visible_evidence():
    info, stage = q.setup()
    assert q.h.digest([info, stage.seal()]) == q.SIGN
    assert len(stage.jobs) == 48
    assert sum(len(v["metrics"]) for v in info.values()) == 9
    assert Counter(tuple(row) for row in stage.jobs.values()) == Counter(
        (k, a, i) for k in q.CASES for a in q.ARMS for i in (1, 2)
    )
    for name in q.CASES:
        messages = {
            a: stage.prompts[k] for k, (n, a, r) in stage.jobs.items() if n == name
        }
        assert messages["original"] == messages["scope"].replace(q.SCOPE + "\n\n", "")
        for a, start in (("control", 7), ("nic", 9)):
            changed = 0
            for x, y in zip(
                messages["original"].splitlines(), messages[a].splitlines(), strict=True
            ):
                if x == y:
                    continue
                cells = x.split("|")
                cells[start : start + 2] = [" * "] * 2
                assert y == "|".join(cells)
                changed += 1
            assert changed == 15 * len(info[name]["metrics"])


def test_invalid_citation_does_not_erase_decision():
    row = {
        "catalog": "open",
        "network": "possible",
        "frontend": "confirmed",
        "why": "some example",
        "evidence": [{"page": 4, "quote": "EXTRA_LATENCY=290ms"}],
    }
    marks = q.parse({4: "EXTRA_LATENCY=290ms"}, row)
    assert marks["config"] and marks["spans"][0][1] == 0
    missing = q.parse({3: "EXTRA_LATENCY=290ms"}, row)
    assert (
        not missing["config"]
        and missing["spans"] == [[-1, -1, 0]]
        and missing["catalog"] == "open"
    )
    with pytest.raises(ValueError):
        q.parse({}, row | {"network": "app"})
