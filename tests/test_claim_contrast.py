"""Independent set checks on the synthetic evidence pairs, including minimality."""

import copy
from itertools import combinations

import pytest

from experiments.log_sample import contrast
from triage.holmes_io import read_response


def refutes(i, rows):
    done = [r for r in rows if r["message"] == "request complete"]
    errors = [r for r in rows if r["message"] == "request error"]

    def some(test):
        return any(test(r["status"], r["path"], r["method"], r["ms"]) for r in done)

    def joined(test):
        return any(e["request"] == d["request"] and test(e, d) for e in errors for d in done)

    rules = [
        lambda: some(lambda s, p, m, t: s > 500),
        lambda: some(lambda s, p, m, t: 500 <= s <= 599),
        lambda: some(lambda s, p, m, t: s == 500),
        lambda: some(lambda s, p, m, t: 505 <= s <= 599),
        lambda: some(lambda s, p, m, t: s >= 500),
        lambda: some(lambda s, p, m, t: s == 503),
        lambda: some(lambda s, p, m, t: s == 500 and m != "POST"),
        lambda: some(lambda s, p, m, t: s == 500 and m == "GET" and p == "/"),
        lambda: some(lambda s, p, m, t: s >= 500 and m == "GET" and p == "/cart"),
        lambda: some(lambda s, p, m, t: s == 500 and p != "/cart"),
        lambda: some(lambda s, p, m, t: s == 200 and m == "GET" and p == "/"),
        lambda: some(lambda s, p, m, t: s == 500 and m == "POST"),
        lambda: joined(lambda e, d: e["severity"] == "error" and d["status"] == 500),
        lambda: joined(lambda e, d: e["severity"] == "error"),
        lambda: joined(lambda e, d: d["status"] == 500),
        lambda: joined(lambda e, d: e["severity"] == "error" and d["method"] == "GET"),
        lambda: joined(lambda e, d: e["severity"] == "warning" and d["status"] >= 500),
        lambda: joined(lambda e, d: d["path"] == "/cart"),
        lambda: some(lambda s, p, m, t: s == 500 and t >= 180),
        lambda: some(lambda s, p, m, t: s == 500 and t > 180),
        lambda: some(lambda s, p, m, t: t > 180 and p == "/" and m == "GET"),
        lambda: len({d["request"] for d in done if d["status"] == 500}) > 1,
        lambda: len({d["request"] for d in done if d["status"] >= 500}) >= 2,
        lambda: (
            len(
                {d["request"] for d in done if d["status"] == 500}
                & {e["request"] for e in errors if e["severity"] == "error"}
            )
            > 1
        ),
    ]
    return rules[i]()


def test_unique_minimal_citations_using_all_subsets_and_one_changed_field():
    tasks, answers = contrast.prepare()
    assert len(answers) == 48
    seen = {}
    for name, questions in tasks.items():
        assert len(questions) == 24
        for ticket, question in questions.items():
            assert set(question) == {"why", "lines"}
            expected = answers[ticket]
            assert expected["reader"] == name
            pair = expected["pair"]
            lines = question["lines"]
            valid = []
            for n in range(len(lines) + 1):
                valid = [refs for refs in combinations(lines, n) if refutes(pair, [lines[k] for k in refs])]
                if valid:
                    break
            assert valid == ([tuple(expected["witness"])] if expected["witness"] else [])
            other = seen.setdefault(pair, question)
            if other is not question:
                assert question["why"] == other["why"] and lines.keys() == other["lines"].keys()
                changed = [
                    field
                    for k, row in lines.items()
                    for field, v in row.items()
                    if other["lines"][k][field] != v
                ]
                assert changed == [expected["field"]]


def test_blind_scores_and_baselines():
    tasks, _ = contrast.prepare()
    saved = read_response(contrast.HERE / "visible_citations.json")
    original = copy.deepcopy(saved)
    scores = contrast.evaluate(saved)
    assert saved == original
    assert scores["total"] == {
        "pairs": 24,
        "detected": 24,
        "exact_witnesses": 24,
        "false_alarms": 0,
        "correct_switches": 24,
        "both_exact": 24,
    }
    for guess in (False, True):
        constant = {
            name: {k: [next(iter(v["lines"]))] if guess else [] for k, v in data.items()}
            for name, data in tasks.items()
        }
        assert contrast.evaluate(constant)["total"]["correct_switches"] == 0


def test_citing_an_unrelated_row_can_keep_decision_but_not_the_witness():
    saved = read_response(contrast.HERE / "visible_citations.json")
    tasks, _ = contrast.prepare()
    ticket = next(k for k, v in saved["a"].items() if v)
    saved["a"][ticket].append(next(k for k in tasks["a"][ticket]["lines"] if k not in saved["a"][ticket]))
    result = contrast.evaluate(saved)["total"]
    assert result["both_exact"] == 23 and result["correct_switches"] == 24


@pytest.mark.parametrize("bad", ["missing", "duplicate", "invented", "wrong_reader", "text"])
def test_invalid_replies_rejected(bad):
    saved = read_response(contrast.HERE / "visible_citations.json")
    ticket = next(k for k, v in saved["a"].items() if v)
    if bad == "missing":
        del saved["a"][ticket]
    elif bad == "duplicate":
        saved["a"][ticket] *= 2
    elif bad == "invented":
        saved["a"][ticket] = ["unknown"]
    elif bad == "wrong_reader":
        saved["b"] = saved["a"]
    else:
        saved["a"][ticket] = "ok"
    with pytest.raises(ValueError):
        contrast.evaluate(saved)
