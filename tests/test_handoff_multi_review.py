"""Synthetic paired review. No historical replies or CLI sessions required."""

import json
from copy import deepcopy

import pytest

from scripts import handoff_multi_review as m

SENTENCE = "frontend 最近5分钟5行日志"
TEXT = "another line\n" + SENTENCE
FORM = {"service": "frontend", "duration": "5", "number": "5", "quote": SENTENCE}
PAIR = {
    "root": 0,
    "alt": 0,
    "field": "cause",
    "claim": "exclude this",
    "open": "cannot exclude this",
    "label": "A",
    "reason": "same scope",
}
ITEM = {
    "cause": PAIR["claim"],
    "alternatives": [{"why_not_ruled_out": PAIR["open"]}],
    "evidence": [],
    "explains": "x",
}
EXPECTED = ("A", "cause", 2, 6, 4, 10)


def context(removed=1):
    page = m.pages.Page(
        4, 2, 3, "frontend", "frontend-12345678-abcde", 300, 1, 5, 5, removed, False
    )
    return [page], set()


def grade(answer, mode="np", reference=EXPECTED):
    return m.evaluate(
        "a", mode, TEXT, context(), {("a", 0): ITEM}, {("a", 0, 0): reference}, answer
    )


def test_shuffled_shared_text_balanced_instruction_order():
    texts = {str(i): f"body {i}" for i in range(24)}
    parsed = list(texts)[:20]
    a = m.plan(texts, parsed)
    assert len(a) == 64 and a == m.plan(
        dict(reversed(list(texts.items()))), list(reversed(parsed))
    )
    assert set(a) == {f"{i:02}" for i in range(1, 65)}
    modes = []
    for (key, mode), text, instruction, schema in a.values():
        modes.append(mode)
        assert text == texts[key] and text not in instruction
        assert list(schema["properties"]) == [m.NAMES[k] for k in mode]
        if len(mode) == 2:
            assert instruction.index(m.NAMES[mode[0]]) < instruction.index(
                m.NAMES[mode[1]]
            )
            assert instruction.count("以下是完整原稿") == 1
        if key not in parsed:
            assert mode == "n"
    assert m.Counter(modes) == {"n": 24, "p": 20, "np": 10, "pn": 10}


def test_short_input_and_repeated_slot_rejected(tmp_path):
    with pytest.raises(ValueError):
        m.plan({"x": "item"}, ["y"])
    job = (("x", "n"), "sample", *m.task("n"))
    for data in [{"02": job}, {"01": job, "02": job}]:
        with pytest.raises(ValueError):
            m.numbers.fixed_jobs(tmp_path, data)


def test_distinct_number_spans_attach_to_the_same_turn_and_query():
    rule = m.bind(m.pages.claims(TEXT), context(), TEXT, rule=True)
    assessed = grade({"claims": [FORM, FORM], "pairs": [PAIR]})
    model = assessed["n"]
    assert len(rule) == len(model) == 1
    assert rule[0][:4] == model[0][:4] == [4, 2, 3, 2]
    assert TEXT[slice(*model[0][-2:])] == SENTENCE
    assert TEXT[slice(*rule[0][-2:])] == "5分钟5行"
    assert assessed["p"][0][-1] == "both" and assessed["valid"]
    assert not m.bind(m.pages.claims(TEXT), context(0), TEXT, rule=True)


def test_uncertain_reference_remains_visible_but_uncredited():
    v = grade({"pairs": [PAIR]}, mode="p", reference=("U", "", -1, -1, -1, -1))
    assert v["valid"] and v["p"][0][-1] == "unsettled"


@pytest.mark.parametrize(
    ("change", "grade_name"),
    [
        ({"label": "B"}, "different"),
        ({"open": "lost"}, "partial"),
        ({"claim": "lost", "open": "lost"}, "off"),
        ({"root": 1}, "invalid"),
    ],
)
def test_recheck_both_quotes_and_label(change, grade_name):
    result = grade({"claims": [FORM], "pairs": [{**PAIR, **change}]})
    assert result["n"] and result["p"][0][-1] == grade_name


@pytest.mark.parametrize(
    "answer", [None, {}, {"claims": []}, {"claims": [], "pairs": [], "third": 1}]
)
def test_reject_unbound_sessions(answer):
    assert not grade(answer)["valid"]


def test_keep_independently_checkable_array_on_other_array_failure():
    r = grade({"claims": [FORM], "pairs": None})
    assert not r["valid"] and r["n"]
    r = grade({"claims": None, "pairs": [PAIR]})
    assert not r["valid"] and r["p"][0][-1] == "both"


def joint():
    def output(d, t):
        return {
            **grade(d, "np" if len(d) == 2 else "p" if "pairs" in d else "n"),
            "usage": {"tokens": t},
        }

    return {
        "targets": {"n": [4], "p": [[0, 0]]},
        "rule": [],
        "sessions": {
            "p": output({"pairs": [PAIR]}, 6),
            "n": output({"claims": [FORM]}, 5),
            "np": output({"claims": [FORM], "pairs": [{**PAIR, "label": "B"}]}, 8),
        },
    }


def test_pairing_reuses_attribution_result_without_double_charging_joint():
    entry = joint()
    original = deepcopy(entry)
    a, b, c = [m.score(entry, meth) for meth in "ABC"]
    assert original == entry
    assert [x["tokens"] for x in (a, b, c)] == [6, 8, 11]
    assert [x["mixed_covered"] for x in (a, b, c)] == [0, 0, 1]
    assert a["p_found"] == c["p_found"] == b["n_found"] == 1
    assert not a["n_found"] and not b["p_found"] and b["pair_different"] == 1
    assert b["total_alerts"] == 2
    assert m.score(json.loads(json.dumps(entry)), "C") == c


def test_keep_only_extra_review_and_no_false_credit_from_empty_results():
    entry = {
        "targets": {"n": [], "p": []},
        "sessions": {"n": {"valid": False, "usage": {}}},
    }
    r = m.score(entry, "only")
    assert not r["positive_covered"] and not r["valid"] and r["incomplete"] == 1
    with pytest.raises(ValueError):
        m.score(entry, "B")


def test_reject_both_joint_sessions_and_spurious_credit():
    entry = joint()
    entry["sessions"]["pn"] = entry["sessions"]["np"]
    with pytest.raises(ValueError):
        m.score(entry, "C")
    del entry["sessions"]["pn"]
    entry["targets"]["p"] = []
    with pytest.raises(ValueError):
        m.score(entry, "C")


def test_public_positions_cover_both_spans_and_prior_reference():
    r = grade({"pairs": [PAIR]}, mode="p")
    refs = {("a", 0, 0): EXPECTED}
    m.check_pairs("a", r["p"], refs)
    for key, value in ((2, "B"), (3, "explains"), (4, 4), (7, 8), (-1, "different")):
        copy = deepcopy(r["p"])
        copy[0][key] = value
        with pytest.raises(ValueError):
            m.check_pairs("a", copy, refs)
    r2 = grade({"pairs": [PAIR, PAIR]}, mode="p")
    m.check_pairs("a", r2["p"], refs)
    r2["p"][1][-1] = "both"
    with pytest.raises(ValueError):
        m.check_pairs("a", r2["p"], refs)


def test_published_counts_validate_upper_bound_and_reply_order():
    r = grade({"claims": [FORM]}, mode="n")
    index = {
        ("a", 4): {
            "sent": "2",
            "visible": "3",
            "total": "5",
            "max_in_window": "4",
            "multiple": "0",
        }
    }
    m.check_pages("a", r["n"], index, 3)
    with pytest.raises(ValueError):
        m.check_pages("a", r["n"], index, 2)
    with pytest.raises(ValueError):
        m.check_pages("a", r["n"] * 2, index, 3)
    index["a", 4]["max_in_window"] = "5"
    with pytest.raises(ValueError):
        m.check_pages("a", r["n"], index, 3)


def test_known_pinned_denominators_without_private_scripts_or_codex():
    with (m.FILE.parent / "CONTRARY_CLAIMS.csv").open(encoding="utf8") as f:
        valid = {r["run"] for r in m.csv.DictReader(f)}
    with (m.FILE.parent / "WINDOW_COUNT_CLAIMS.csv").open(encoding="utf8") as f:
        cases = {r["case"] for r in m.csv.DictReader(f)}
    texts = dict.fromkeys(cases, "")
    jobs = m.plan(texts, valid)
    refs = m.judge.reference()
    entries = {
        case: {
            "steps": {"terminal": 30},
            "targets": m.targets(case, refs),
            "rule": [],
            "sessions": {},
        }
        for case in texts
    }
    for slot, ((case, mode), *_) in jobs.items():
        result = {m.NAMES[k]: [] for k in mode}
        entries[case]["sessions"][mode] = {
            "slot": slot,
            "event": "a" * 64,
            "usage": {"tokens": 8, "cached": 1, "output": 2, "seconds": 0.1},
            **m.evaluate(case, mode, "", ([], set()), {}, refs, result),
        }
    totals = m.summarize(entries)
    assert [x["calls"] for x in totals.values()] == [20, 20, 40, 4]
    assert totals["A"]["mixed"] == 2 and totals["C"]["mixed_covered"] == 0
    assert totals["only"]["n_reference"] == 1
    first, second = list(jobs.values())[:2]
    for ((k, mode), *_), slot in ((first, "02"), (second, "01")):
        entries[k]["sessions"][mode]["slot"] = slot
    with pytest.raises(ValueError):
        m.summarize(entries)
