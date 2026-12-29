"""Public wording and synthetic sessions only. No model calls or private traces."""

from collections import Counter
from copy import deepcopy

import pytest

from scripts import handoff_disagreement as d


def test_full_reads_reverse_only_joint_order_for_the_same_twenty_texts():
    texts = {str(i): f"draft {i}" for i in range(24)}
    old = d.review.plan(texts, list(texts)[:20])
    jobs = d.full_plan(old, texts)
    expected = {
        (case, mode[::-1]) for (case, mode), *_ in old.values() if len(mode) == 2
    }
    for case, _ in list(expected):
        expected.update({(case, "n"), (case, "p")})
    assert len(jobs) == len(expected) == 60
    assert {key for key, *_ in jobs.values()} == expected
    for (case, mode), text, ask, schema in jobs.values():
        assert (text, ask, schema) == (texts[case], *d.review.task(mode))


def test_guards_balance_both_groups_and_defer_only_the_disputed_texts():
    rows = d.guards()
    jobs = d.guard_plan(rows)
    assert len(jobs) == len(rows) == 60
    assert {case for (case, _), *_ in jobs.values()} == set(rows)
    counts = Counter((k.startswith("s"), mode) for (k, mode), *_ in jobs.values())
    for mode in ("np", "pn"):
        assert counts[True, mode] == 12 and counts[False, mode] == 18
    assert not d.guard_plan(rows, set())
    keys = {"s22", "a06"}
    deferred = d.guard_plan(rows, keys)
    assert len(deferred) == 2
    for (k, mode), text, ask, schema in deferred.values():
        assert k in keys and mode == "n"
        assert (text, ask, schema) == (rows[k][0], *d.review.task("n"))


def test_keep_agreed_pages_and_require_confirmation_per_disputed_page():
    j = {"valid": True, "n": [[35], [28]], "p": [[0, 1]]}
    n = {"valid": True, "n": [[13], [99]]}
    p = {"valid": True, "p": [[1, 0]]}
    entry = {
        "rule": [[13], [28]],
        "sessions": {"np": j, "n": n, "p": p},
        "targets": {"n": [13, 35], "p": []},
    }
    original = deepcopy(entry)
    assert d.resolve(entry, "A") == ({28, 35}, j["p"], [j])
    assert d.resolve(entry, "B") == ({13, 28, 35}, j["p"], [j])
    assert d.resolve(entry, "C") == ({13, 28}, j["p"], [j, n])
    found, pairs, reads = d.resolve(entry, "D")
    assert found == {13, 99} and pairs == p["p"]
    assert len(reads) == 2 and n in reads and p in reads
    assert entry == original


@pytest.mark.parametrize("pages", [[], [[1, 1, 2, 1, 5, 12]]])
def test_agreement_depends_on_query_identity_and_costs_one_read(pages):
    j = {"valid": True, "n": pages, "p": []}
    entry = {
        "rule": [[1, 1, 2, 1, 2, 14]] if pages else [],
        "sessions": {"pn": j},
    }
    assert not d.dispute(entry)
    assert d.resolve(entry, "C") == ({1} if pages else set(), [], [j])


def test_missing_joint_is_not_an_evidence_based_disagreement():
    entry = {"rule": [[1]], "sessions": {"np": {"valid": False}}}
    assert not d.dispute(entry)


@pytest.mark.parametrize(
    ("rule", "joint", "second", "expected"),
    [([[1]], [], [], set()), ([], [[1]], [[1]], {1})],
)
def test_single_source_guard_needs_independent_confirmation(
    rule, joint, second, expected
):
    j = {"valid": True, "n": joint, "p": []}
    n = {"valid": True, "n": second}
    entry = {"rule": rule, "sessions": {"pn": j, "n": n}}
    assert d.dispute(entry)
    assert d.resolve(entry, "C") == (expected, [], [j, n])


def test_invalid_secondary_cannot_confirm_and_stays_missing():
    entry = {
        "truth": True,
        "rule": [[1]],
        "equal": [],
        "sessions": {
            "np": {"valid": True, "usage": {}, "n": [], "p": []},
            "n": {"valid": False, "usage": {}, "n": [[1]]},
        },
    }
    hits, _, reads = d.resolve(entry, "C")
    assert not hits and len(reads) == 2
    stats = d.score(entry, "C")
    assert stats["incomplete"] == stats["missing_positive"] == 1
    assert stats["fn"] == stats["tp"] == 0


def test_guard_equal_bound_is_silent_when_the_historical_rule_fires():
    text, truth, page, equal = d.guards()["s22"]
    assert not truth
    rule = d.guard_read(text, page, equal, list(d.p.claims(text)), rule=True)
    assert d.pages(rule["n"]) == {1}
    assert not rule["equal"]


def test_published_trial_replays_scheduled_reads_and_counts():
    data = d.h.get(d.FILE)
    totals = d.summarize(data)
    full = totals["full"]
    assert [full[k]["calls"] for k in "ABCD"] == [20, 20, 21, 40]
    assert all(row["n_found"] == 4 and row["p_found"] == 2 for row in full.values())
    assert [totals["wording"][k]["fp"] for k in "ABC"] == [0, 1, 0]
    assert [totals["independent"][k]["fp"] for k in "ABC"] == [1, 1, 1]
    assert sum(len(r["sessions"]) for r in data.values()) == 147
    for entry in data.values():
        if "truth" in entry:
            assert ("n" in entry["sessions"]) == d.dispute(entry)
    data["a10"]["sessions"].pop("n")
    with pytest.raises(ValueError):
        d.validate(data)
