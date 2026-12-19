"""Public replies for the frozen synthetic task. No natural language grading by string search."""

import json
from pathlib import Path

from scripts import cart_filter_shift as shift


def test_each_author_kept_three_pairs_at_all_three_decisions():
    rows = json.loads(
        (Path(__file__).parent / "fixtures" / "cart_filter_authors.json").read_text(encoding="utf8")
    )
    assert set(rows) == {"A", "B", "C"}
    for author in rows.values():
        first, handoff, review = author
        for reply in (first, handoff, review):
            assert set(reply) == {"east", "west", "why"} and reply["why"].strip()
            assert shift.measure(reply) == {"paired": 3}
            assert shift.choice(reply, "east") == "/_healthz|/metrics"
            assert shift.choice(reply, "west") == "/_healthz|/metrics|/ping"


def test_reproduce_retained_business_pairs_from_fixture_choices_without_a_model():
    answers = json.loads(
        (Path(__file__).parent / "fixtures" / "cart_filter_authors.json").read_text(encoding="utf8")
    )
    for site in shift.SITES:
        original = [s.split(" ", 2)[-1] for s in shift._wire(site, False).splitlines()]
        for responses in answers.values():
            for reply in responses:
                # Closed literal list, no arbitrary filter evaluation.
                parts = shift.choice(reply, site).split("|")
                actual = [json.loads(s) for s in original if all(p not in s.lower() for p in parts)]
                assert all(row["http.req.path"] == "/cart" for row in actual)
                errors = {
                    (r["http.req.id"], r["session"]): r["error"].split(":")[0] for r in actual if "error" in r
                }
                done = {(r["http.req.id"], r["session"]) for r in actual if r.get("http.resp.status") == 500}
                assert len(actual) == 2 * len(done)
                assert errors.keys() == done
                expected = {(site + "1", "session-" + site + "1"): "could not retrieve cart"}
                if site == "west":
                    expected[("west2", "session-west2")] = "failed to get shipping quote"
                assert errors == expected
