"""Controls for first reports, same-evidence handoff and separately acquired evidence."""

from collections import Counter
from copy import deepcopy
from itertools import product

import handoff_authors as h
import pytest

BOTH = ["front", "pay"]


def _answer(ticket, audit=False, choice=BOTH):
    t, n, _ = h._facts(h.pages(ticket, choice), h._records(ticket)[1] if audit else ())
    return {
        "slow_ok": n if "front" in choice else None,
        "note": "",
        **{k: sorted(i for i in t if t[i] == k) for k in ("declined", "timeout", "pending")},
    }


@pytest.mark.parametrize("ticket", h.CASES)
def test_visible_rows_are_identifiable_but_one_outcome_requires_new_evidence(ticket):
    before = _answer(ticket)
    after = _answer(ticket, True)
    assert len(before["pending"]) == 1 and not after["pending"]
    assert before["slow_ok"] == after["slow_ok"] == {1: 2, 2: 3, 3: 1}[h.CASES[ticket][0]]
    assert len(before["declined"]) + len(before["timeout"]) == 4
    [key] = before["pending"]
    assert h.evaluate(ticket, BOTH, after)[key] == "unsupported"
    assert h.evaluate(ticket, BOTH, before, audit=True)[key] == "missed"
    assert h.evaluate(ticket, BOTH, after, audit=True)[key] == "verified"
    assert h.evaluate(ticket, BOTH, before)[key] == "waiting"


@pytest.mark.parametrize("pair", [1, 2, 3])
def test_matched_counts_and_naive_operation_join_do_not_distinguish_attempts(pair):
    members = [k for k, (group, _) in h.CASES.items() if group == pair]
    assert len(members) == 2
    assert len({a for a, p in h.ROSTERS.items() if set(members) & set(p)}) == 2
    rates = []
    for k in members:
        events = [h._parse(line)[1] for line in h._records(k)[0]]
        front = [e for e in events if e["kind"] == "front"]
        pay = [e for e in events if e["kind"] == "pay"]
        naive = sum(
            e["http"] == "500"
            and int(e["ms"]) >= 1000
            and any(p["outcome"] == "declined" and e["op"] == p["op"] for p in pay)
            for e in front
        )
        direct = sum(
            e["http"] == "500"
            and int(e["ms"]) >= 1000
            and any(p["outcome"] == "declined" and e["req"] == p["req"] for p in pay)
            for e in front
        )
        assert direct == len(_answer(k)["declined"]) < naive
        rates.append(
            (Counter((e["ms"], e["http"]) for e in front), Counter(e["outcome"] for e in pay), naive, direct)
        )
    assert rates[0][:3] == rates[1][:3] and rates[0][3] != rates[1][3]


@pytest.mark.parametrize("ticket", h.CASES)
def test_permutations_and_repeated_queries_change_neither_counts_nor_evidence(ticket):
    for choices in product(h.MENU, repeat=2):
        p = h.pages(ticket, list(choices))
        expected = h._facts(p)
        for page in p:
            page["lines"].reverse()
        assert h._facts(p[::-1] + p) == expected
        for flag in (False, True):
            answer = _answer(ticket, flag, list(choices))
            assert set(h.evaluate(ticket, list(choices), answer, audit=flag).values()) <= {
                "verified",
                "waiting",
            }


def test_omission_unanswered_and_wrong_links_are_not_the_same():
    a = _answer("V2")
    wrong = a["declined"].pop()
    omitted = a["timeout"].pop()
    deferred = a["timeout"].pop()
    a["timeout"].append(wrong)
    a["pending"].append(deferred)
    a["slow_ok"] += 1
    verdict = h.evaluate("V2", BOTH, a)
    assert verdict[wrong] == verdict["slow_ok"] == "contradicted"
    assert verdict[omitted] == verdict[deferred] == "missed"
    assert h.evaluate("V2", ["front"], a)[wrong] == "unsupported"


def test_count_without_the_full_front_page_supports_only_a_lower_bound():
    a = _answer("V2", choice=["tail"])
    assert h.evaluate("V2", ["tail"], a)["slow_ok"] == "waiting"
    a["slow_ok"] = 3
    assert h.evaluate("V2", ["tail"], a)["slow_ok"] == "unsupported"
    a["slow_ok"] = 0
    assert h.evaluate("V2", ["tail"], a)["slow_ok"] == "contradicted"


def test_author_outputs_never_supply_queries_or_access_a_future_page():
    for choice in (["front|pay"], [], ["front"] * 3, ["audit"], "tail"):
        with pytest.raises(ValueError):
            h.pages("J7", choice)
    item = _answer("J7")
    for wrong in (dict(item, slow_ok=True), dict(item, pending=item["declined"]), dict(item, timeout="E")):
        with pytest.raises(ValueError):
            h.claims(wrong)
    pages = h.packet("ash", "draft", {"J7": BOTH, "S4": BOTH})
    assert "audit" not in pages
    assert all("audit" not in h.packet("ash", phase) for phase in ("choose", "handoff", "review"))


def test_corrupt_evidence_cannot_override_an_earlier_row():
    reads = h.pages("V2", BOTH)
    duplicate = deepcopy(reads[0])
    duplicate["lines"][0] += " extra=wrong"
    with pytest.raises(ValueError):
        h._facts(reads + [duplicate])
    links = h._records("V2")[1]
    with pytest.raises(ValueError):
        h._facts(reads, links + links)


def test_distinguish_omitting_a_real_target_from_retracting_a_spurious_row():
    good = _answer("J7")
    bad = deepcopy(good)
    bad["timeout"].append("E999")
    first, second = (h.evaluate("J7", BOTH, answer) for answer in (bad, good))
    assert h.summary({"J7": {"draft": first, "handoff": second}})["repaired"] == 1
    assert h.summary({"J7": {"draft": second, "handoff": first}})["regressed"] == 1


def test_count_only_original_observable_mistakes_as_repaired():
    good = _answer("V2")
    bad = deepcopy(good)
    bad["timeout"].append(bad["declined"].pop())
    bad["slow_ok"] = 99
    grades = [h.evaluate("V2", BOTH, a) for a in (bad, good)]
    report = h.summary(
        {
            "V2": {
                "draft": grades[0],
                "handoff": grades[1],
                "update": h.evaluate("V2", BOTH, _answer("V2", True), audit=True),
            }
        }
    )
    assert report["repaired"] == 2 and report["resolved_after_audit"] == 1
    assert h.summary({"V2": {"draft": grades[1], "handoff": grades[0]}})["regressed"] == 2
