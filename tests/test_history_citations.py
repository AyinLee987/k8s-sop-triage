"""Only the four explicitly listed, checked-in FL learning runs and synthetic rows."""

from collections import Counter
from pathlib import Path

import pytest
from test_visible_failures import logs, pair, record

from experiments.log_sample import history_citations as history
from triage.holmes_io import read_response


@pytest.fixture(scope="module")
def evidence():
    return history.load()


def saved():
    return read_response(Path(__file__).parent / "fixtures/history_citations.json")["answers"]


def test_projection_hides_source_identifiers_and_keeps_line_numbers():
    a, b = pair()
    raw = record([logs("other", a, b, omitted=12)], [logs(a, b)], obj="frontend")
    data = history.project(raw, (1, 2))
    assert data == [
        {
            "page": "A",
            "shown": 3,
            "rows": [[2, 1, 1, "home", "E", None, None], [3, 1, 1, "home", "C", 500, 12]],
        },
        {
            "page": "B",
            "shown": 2,
            "rows": [[1, 1, 1, "home", "E", None, None], [2, 1, 1, "home", "C", 500, 12]],
        },
    ]
    with pytest.raises(ValueError):
        history.project(raw, (99,))


def test_panel_material_is_typed_and_fixed(evidence):
    tasks, labels = history.prepare(evidence)
    assert len(tasks) == 4 and len(labels) == 40
    pages = [page for group in evidence.values() for page in group]
    assert len(pages) == 10 and sum(p["shown"] for p in pages) == 966
    rows = [r for p in pages for r in p["rows"]]
    assert Counter(r[4] for r in rows) == {"C": 397, "E": 60}
    for number, request, session, route, kind, code, ms in rows:
        assert all(type(x) is int for x in (number, request, session))
        assert route in {"home", "product", "cart", "add", "checkout"}
        if kind == "C":
            assert type(ms) is type(code) is int
        else:
            assert ms is code is None
    for score in history.replay().values():
        assert score["positive"] == score["negative"] == score["correct_minimal"] == 20
        assert score["false_alarms"] == 0


def test_evidence_is_not_a_single_expected_answer_string(evidence):
    key = "dc6fc4"
    answers = saved()
    assert set(answers["read"][key]).isdisjoint(answers["code"][key])
    for group in answers.values():
        assert history.evaluate(evidence, group)["details"][key]["result"] == "minimal"
    group = answers["read"]
    for citations, verdict in [
        (["B25", "B10"], "insufficient"),
        (["B25", "B25"], "insufficient"),
        (["B25", "B72", "B10"], "redundant"),
        (["B25", "B999"], "unknown_line"),
        ([], "miss"),
    ]:
        group[key] = citations
        assert history.evaluate(evidence, group)["details"][key]["result"] == verdict


def test_same_request_on_two_pages_is_never_two_distinct_requests(evidence):
    tasks, labels = history.prepare(evidence)
    assert tasks["panel4"]["questions"]["d9d8d5"]
    rows = history._index(evidence)["panel4"]
    query = labels["d9d8d5"][1]
    assert history._matching(query, rows) == 3
    assert history._matching(dict(query, pages="D"), rows) == 3
    assert history._matching(dict(query, pages="E"), rows) == 3
    assert history._matching(dict(query, pages="BDE"), rows) == 6


def test_no_cross_page_pairs_or_wrong_boundaries():
    q = history._test("example", "checkout", 500, lo=180, hi=180, paired=True, at_least=1)
    rows = {"A5": (1, 2, "checkout", "C", 500, 180), "B9": (1, 2, "checkout", "E", None, None)}
    assert history._matching(q, rows) == 0
    rows["A6"] = rows["B9"]
    assert history._matching(q, rows) == 1
    assert history._matching(dict(q, lo=181), rows) == history._matching(dict(q, hi=179), rows) == 0


def test_incomplete_submission_does_not_drop_a_difficult_case(evidence):
    answers = saved()["read"]
    answers.popitem()
    with pytest.raises(ValueError):
        history.evaluate(evidence, answers)
