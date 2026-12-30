"""R290. Restore an anonymous synthetic archive without sessions, tools or models."""

import json
from pathlib import Path

import pytest

from scripts import endpoint_cue_archive as a

q = a.q


@pytest.fixture
def archive(monkeypatch):
    probe = {
        "interval_s": 180,
        "offsets": [[1, 2], [1, 2]],
        "rows": [
            {
                "service": "cartservice",
                "container": "main",
                "mode": "grpc",
                "success": 20,
                "failed": 0,
                "unknown": 0,
                "status": "ok",
                "slow": 5,
            }
        ],
    }
    paper = {"answer": "unpublished original", "probe": probe}
    monkeypatch.setattr(
        q.old, "check", lambda: {"cases": dict.fromkeys(q.CASES, paper)}
    )
    report = a.h.encode(
        {
            "root_causes": [
                {
                    "object": "shop/Pod/cartservice-68dc87ddd9-87zvt",
                    "cause": "private cause",
                    "role": "primary",
                    "mechanism": "network",
                }
            ]
        }
    )
    reports, reviews = {}, {}
    for j, (k, arm, n) in q.dispatches().items():
        if k != "FL02" or (arm, n) == ("C+", 2):
            reviews[j] = {"issue": "exit", "usage": None, "marks": None}
            continue
        raw = {
            "report": report,
            "basis": "private basis",
            "quote": paper["answer"],
            "action": "补充",
            "references": [] if arm.startswith("A") else ["E01"],
        }
        reports[k, arm, n] = raw
        reviews[j] = {
            "issue": "",
            "usage": [10, 2, 1],
            "marks": q.v.inspect(paper, arm[0], raw),
        }
    jobs = q.grades(reports).jobs
    grades = {}
    for j, (_, arm, n, i) in jobs.items():
        mark = {"causes": [["对", "对"]], "extra": 0, "success": True, "strict": True}
        failed = (arm, n, i) == ("B+", 1, 2)
        grades[j] = {
            "issue": "content" if failed else "",
            "usage": [10, 2, 1],
            "marks": None if failed else mark,
        }
    grid = q.grid(reviews, jobs, grades)
    monkeypatch.setattr(q, "review", lambda root: (reports, reviews))
    monkeypatch.setattr(
        q, "execute", lambda root: (grid, {"raw": "private grade"}, grades)
    )

    def costs(folder, records):
        assert folder == Path("synthetic") / (
            "cue290" if records is reviews else "judge290"
        )
        count = sum(row["usage"] is not None for row in records.values())
        return {"reconnects": 0, "total": [count * 10, count * 2, count]}

    monkeypatch.setattr(q.old.usage, "costs", costs)
    return json.loads(a.h.encode(a.recover(Path("synthetic"))))


def job(data, arm):
    return next(
        j for j, task in data["review_jobs"].items() if task == ["FL02", arm, 1]
    )


def test_restore_only_labels_and_account_for_missing(archive):
    assert len(archive["review"]) == 60
    assert len(archive["claims"]) == 11 and len(archive["grade"]) == 22
    assert archive["usage"]["review"]["total"] == [110, 22, 11]
    assert archive["usage"]["grade"]["total"] == [220, 44, 22]
    assert all(
        rec["roots"] == [[["cartservice"], "primary", "network"]]
        for rec in archive["claims"]
    )
    assert all(
        s not in a.h.encode(archive) for s in ("private", "87zvt", "unpublished")
    )
    result = a.derive(archive)
    assert result == archive["summary"]
    assert result["totals"]["A+"]["endpoints"] == 1
    assert result["totals"]["C+"]["missing"] == 18
    assert result["totals"]["B+"]["missing"] == 17
    assert result["cases"]["FL02"]["C+"]["v4"] == "missing"


@pytest.mark.parametrize(
    ("arm", "refs"),
    [
        ("A", ["E01"]),
        ("A+", ["E01"]),
        ("B+", ["E02"]),
        ("C", ["E01", "E01"]),
        ("C+", "E01"),
    ],
)
def test_reject_unavailable_or_invalid_references(archive, arm, refs):
    archive["review"][job(archive, arm)]["marks"]["refs"] = refs
    with pytest.raises(ValueError):
        a.derive(archive)


def test_null_refs_preserve_invalid_citation_without_dropping_vote(archive):
    archive["review"][job(archive, "C")]["marks"]["refs"] = None
    assert a.derive(archive) == archive["summary"]


@pytest.mark.parametrize("table", ["review_jobs", "grade_jobs"])
def test_swapped_dispatch_is_invalid_even_with_identical_task_set(archive, table):
    jobs = archive[table]
    jobs["001"], jobs["002"] = jobs["002"], jobs["001"]
    with pytest.raises(ValueError):
        a.derive(archive)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["review"].pop("001"),
        lambda d: d["review"][job(d, "A")].update(issue="exit"),
        lambda d: d["claims"].pop(),
        lambda d: d["claims"].__setitem__(1, d["claims"][0]),
        lambda d: d["claims"][0].update(task=["FL02", "C+", 2]),
        lambda d: d["claims"][0].update(roots=[]),
        lambda d: d["claims"][0].update(roots=[[]]),
        lambda d: d["claims"][0].update(roots=None),
        lambda d: d["claims"][0]["roots"][0].__setitem__(1, "secondary"),
        lambda d: d["claims"][0]["roots"][0][0].append("unknown-service"),
        lambda d: d["claims"][0].update(report="private"),
        lambda d: d["grade"].pop("001"),
        lambda d: d["grade"]["001"].update(issue="exit"),
        lambda d: d["grade_jobs"].update({"001": d["grade_jobs"]["002"]}),
    ],
)
def test_missing_duplicate_or_inconsistent_records(archive, mutate):
    mutate(archive)
    with pytest.raises(ValueError):
        a.derive(archive)


def test_digest_and_recomputation_both_required(archive, monkeypatch):
    monkeypatch.setattr(a.h, "get", lambda path: archive)
    monkeypatch.setattr(a, "DIGEST", a.h.digest(archive))
    assert a.check() == archive
    archive["summary"]["totals"]["A"]["v4"] += 1
    with pytest.raises(ValueError):
        a.check()
    monkeypatch.setattr(a, "DIGEST", a.h.digest(archive))
    with pytest.raises(ValueError):
        a.check()


def test_frozen_review_and_grading_coverage():
    d = a.check()
    t = d["summary"]
    assert len(d["claims"]) == 59 and len(d["grade"]) == 118
    assert sum(bool(r["issue"]) for r in d["grade"].values()) == 1
    assert t["cases"]["FL09"]["C+"]["v4"] == "missing"
    assert t["cases"]["FL04"]["A"]["v4"] == "missing"
    assert t["cases"]["FL04"]["B"]["v4"] == "split"
    assert t["cases"]["FL04"]["C+"]["strict"] == "split"
    assert t["comparisons"]["A+ vs C"]["v4"]["harm"] == ["FL04", "FL03"]
    assert t["comparisons"]["C+ vs C"]["v4"]["harm"] == []
    assert t["comparisons"]["C+ vs B+"]["v4"]["rescue"] == ["FL04", "FL03"]
    assert [t["totals"][arm]["v4"] for arm in q.ARMS] == [2, 2, 2, 2, 4, 3]
    assert [t["totals"][arm]["strict"] for arm in q.ARMS] == [2, 2, 2, 2, 4, 2]
