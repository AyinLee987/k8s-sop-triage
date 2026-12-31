"""Recompute published R332 comparisons from case-level choices and blinded ballots."""

from scripts import enum_result as result
from scripts import enum_view as view


def test_published_slots_and_decision():
    x = result.verified()
    stats = x["score"]
    assert sum(m["calls"] for m in x["usage"].values()) == 440
    assert not any(m["issues"] for m in x["usage"].values())
    assert not stats["advance"]
    assert {k for k, v in stats["gate"].items() if not v} == {
        "safe",
        "comparable",
        "other",
    }
    assert stats["other"]["sign"]["positive_cases"] == ["q078"]
    assert stats["all"]["rounds"]["1"]["new_wrong_send_cases"] == ["q014"]
    assert "q014" in stats["all"]["rounds"]["2"]["gain_cases"]
    assert all(x["shared"][v]["both"] == 0 for v in ("1", "2"))


def test_public_projection_and_net_tickets():
    display = view.frames()
    assert view.PAGE.read_text(encoding="utf8") == view.render(display)
    summaries = {k: [] for k in display["cases"]}
    for k, row in display["cases"].items():
        for r in ("1", "2"):
            a, b = [row["entries"][arm + r] for arm in ("A", "B")]
            target = row["target"]
            summaries[k].append((b["service"] == target) - (a["service"] == target))
    assert sum(sum(v) for v in summaries.values()) == 8
    assert sum(sum(v) > 0 for v in summaries.values()) == 5
    assert sum(sum(v) < 0 for v in summaries.values()) == 0
    assert [k for k, v in summaries.items() if v[0] * v[1] == -1] == ["q014"]
