"""The blind check must not depend on historical data in CI."""

import json
import random
from copy import deepcopy

import pytest
from test_trajectory_cost import SECRET, fixture, result

from scripts import log_reading_trial as trial


def row(number, path="/cart/checkout", method="POST", message="request complete", status=200, took=180):
    return json.dumps(
        {
            "http.req.id": SECRET + str(number),
            "http.req.path": path,
            "http.req.method": method,
            "message": message,
            "http.resp.status": status,
            "http.resp.took_ms": took,
            "notes": {"payment": SECRET, "reason": SECRET},
        }
    )


def page():
    return "\n".join(
        [
            row(1, status=502, took=190),
            row(1, message="request error"),
            row(2, "/product/ABCDEFGHIJ", "GET", status=500, took=199),
            row(3),
            row(4, took=179),
            row(5, f"/{SECRET}", SECRET, SECRET),
            row(6, took=3, status=503),
            row(7, message="request error"),
            row(8, "/product/ABCDEFGHIJ", "POST", took=90),
            row(9, "/product/ABCDEFGHIJ", "GET", took=179),
        ]
    )


def test_minimal_projection_preserves_page_local_matches():
    rows = trial.project(page(), random.Random(42))
    assert rows[0]["http.req.id"] == rows[1]["http.req.id"]
    assert rows[0]["http.req.id"] != rows[2]["http.req.id"]
    assert rows[5]["message"] == "detail" and len(rows[5]) == 4
    assert trial.reference(rows) == [7, 3, 3, 1, rows[2]["http.req.id"], 199, 1, 190, 1]
    text = str(trial.layouts(rows))
    assert SECRET not in text and "ABCDEFGHIJ" not in text and "payment" not in text
    assert trial.reference(rows[2:3])[-2] is None
    assert trial.project("{}", random.Random(1))[0]["http.req.id"] is None


@pytest.mark.parametrize(
    "bad",
    [
        row(0, status=True),
        row(0, took=True),
        row(1, status=600),
        row(0, took=-1),
        '{"http.req.id":[]}',
        '{"http.req.id":""}',
        '{"message":"request error"}',
        '{"message":"ok","message":"request started"}',
        "\n".join(row(i) for i in range(901)),
    ],
    ids=[
        "bool-status",
        "bool-duration",
        "status",
        "negative",
        "array",
        "empty",
        "missing",
        "duplicate",
        "too-many",
    ],
)
def test_fail_closed_for_pages_with_uninterpretable_data(bad):
    with pytest.raises(ValueError):
        trial.project(bad, random.Random(1))


@pytest.mark.parametrize(
    "body", [row(1, message="request error"), row(1) + "\n" + row(1, took=23), row(1) + "\n" + row(2)]
)
def test_require_unambiguous_max_and_request_ids(body):
    with pytest.raises(ValueError, match="ambiguous"):
        trial.reference(trial.project(body, random.Random(5)))


def make_stage(tmp_path, monkeypatch):
    src = tmp_path / "source"
    src.mkdir()
    sample = {name: 1 for name in trial.SAMPLE}
    monkeypatch.setattr(trial, "SAMPLE", sample)
    files = []
    for stem in sample:
        path = src / (stem + ".json")
        data = fixture([result(page(), params={"pod_name": "frontend-" + SECRET})])
        path.write_text(json.dumps(data))
        files.append(path)
    monkeypatch.setattr(trial, "sources", lambda _: files)
    out = tmp_path / "session"
    trial.stage(src, out, 42)
    return src, out


def test_balanced_assignment_no_raw_metadata_and_no_overwrite(tmp_path, monkeypatch):
    src, out = make_stage(tmp_path, monkeypatch)
    plan = json.loads((out / "local" / "plan.json").read_bytes())
    for who, pages in plan["readers"].items():
        text = (out / (who + ".txt")).read_text(encoding="utf8")
        assert all(value not in text for value in (SECRET, "FL", "ABCDEFGHIJ", "expected", "seed"))
        for style in trial.STYLES:
            assert sum(v["style"] == style for v in pages.values()) == 2
    for letter in "ABCDEF":
        group = [p[letter] for p in plan["readers"].values()]
        assert len({p["run"] for p in group}) == 1
        assert {p["style"] for p in group} == set(trial.STYLES)
        assert all(p["expected"] == group[0]["expected"] for p in group)
    with pytest.raises(FileExistsError):
        trial.stage(src, out, 42)
    other = tmp_path / "other"
    trial.stage(src, other, 42)
    for f in out.rglob("*"):
        if f.is_file():
            assert f.read_bytes() == (other / f.relative_to(out)).read_bytes()


def test_scoring_preserves_mistakes_and_does_not_return_values(tmp_path, monkeypatch):
    _, out = make_stage(tmp_path, monkeypatch)
    plan = json.loads((out / "local" / "plan.json").read_bytes())
    answers = deepcopy(
        {who: {letter: p["expected"] for letter, p in pages.items()} for who, pages in plan["readers"].items()}
    )
    totals = trial.score(plan, answers)["totals"]
    assert all(s["correct"] == s["fields"] == 54 and s["perfect"] == s["pages"] == 6 for s in totals.values())
    answers["reader-1"]["A"][6] = True  # one is an integer, not a boolean
    answers["reader-1"]["A"][4] = SECRET
    summary = trial.score(plan, answers)
    assert SECRET not in json.dumps(summary)
    assert summary["misses"] == [{"page": "A", "style": "original", "fields": ["max_id", "checkout_slow"]}]
    assert summary["totals"]["original"]["correct"] == 52
    answers["reader-1"]["A"].pop()
    with pytest.raises(ValueError, match="nine"):
        trial.score(plan, answers)
    del answers["reader-1"]["A"]
    with pytest.raises(ValueError, match="page"):
        trial.score(plan, answers)
    del answers["reader-1"]
    with pytest.raises(ValueError, match="three"):
        trial.score(plan, answers)
