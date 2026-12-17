"""Local blind booklets, using only synthetic investigations and synthetic decisions."""

import json

import pytest
from test_review_scope_trial import _case
from test_trajectory_draft import limited, load, save
from test_trajectory_review import ARGS, log_trace

from scripts import review_pairs, review_split, trajectory_review

_REJECTED = (ValueError, OSError)


def _sheet(tmp_path, *, wording=True, scope=True):
    src, batch, sheet = (tmp_path / p for p in ("src", "batch", "sheet"))
    src.mkdir()
    # Same question, separate investigations. Respect the reuse of identical
    # variants within a run, without collapsing the distinct runs together.
    cases = [
        _case(True),
        limited(),
        log_trace([("success", ARGS, "visible line")]),
        {"record_only": True},
        {"result": "not a report"},
    ]
    for i, raw in enumerate(cases, 1):
        save(src / f"FL01-r{i}.json", raw)
    trajectory_review.prepare(src, batch)
    review_pairs.prepare(batch, sheet, source=src, wording=wording, scope_trial=scope)
    return sheet


@pytest.fixture
def split_batch(tmp_path):
    sheet = _sheet(tmp_path)
    root = tmp_path / "books"
    review_split.split(sheet, root)
    return sheet, root, tmp_path / "merged.json"


@pytest.mark.parametrize(
    "wording, scope, count, distinct", [(False, False, 1, 3), (True, False, 2, 5), (True, True, 3, 6)]
)
def test_one_view_per_run_per_booklet_and_exact_round_trip(tmp_path, wording, scope, count, distinct):
    sheet = _sheet(tmp_path, wording=wording, scope=scope)
    root = tmp_path / "books"
    before = {f.name: f.read_bytes() for f in sheet.iterdir()}
    key = load(sheet / "private.json")
    original = load(sheet / "reports.json")
    answers = original["answers"]
    assert len(answers) == distinct
    owner = {}
    for ticket, row in key["runs"].items():
        codes = {row["original"], *(a["code"] for a in row["arms"].values())} - {None}
        assert not codes.intersection(owner)
        owner.update(dict.fromkeys(codes, ticket))
    assert set(owner) == set(answers)

    review_split.split(sheet, root)
    assert (root / "private.json").is_file()
    books = sorted(p for p in root.iterdir() if p.is_dir())
    assert [p.name for p in books] == [f"r{i}" for i in range(1, count + 1)]
    batches, totals = set(), []
    judgments = dict(zip(answers, [False, None, True] * 2, strict=False))
    seen = set()
    for book in books:
        assert {p.name for p in book.iterdir()} == {"reports.json", "grades.json"}
        packet, marks = (load(book / f"{part}.json") for part in ("reports", "grades"))
        assert set(packet) == {"batch", "answers"}
        assert set(marks) == {"batch", "grades"}
        assert packet["batch"] == marks["batch"] and packet["batch"] not in batches
        batches.add(packet["batch"])
        ids = set(packet["answers"])
        assert ids and ids.isdisjoint(seen)
        assert len({owner[code] for code in ids}) == len(ids)
        assert packet["answers"] == {code: answers[code] for code in ids}
        assert marks["grades"] == dict.fromkeys(ids)
        marks["grades"] = {code: judgments[code] for code in ids}
        save(book / "grades.json", marks)
        totals.append(len(ids))
        seen.update(ids)
    assert seen == set(answers) and max(totals) - min(totals) <= 1

    merged = tmp_path / "merged.json"
    review_split.merge(sheet, root, merged)
    assert load(merged) == {"batch": original["batch"], "grades": judgments}
    result = review_pairs.score(sheet, merged, tmp_path / "score")
    assert result["report_check"] == "verified"
    assert result["arms"]["wording" if wording else "baseline"]["abstain"] == 1
    assert result["arms"]["baseline"]["record_only"] == 1
    assert {f.name: f.read_bytes() for f in sheet.iterdir()} == before


def _expect_rejection(sheet, root, merged):
    with pytest.raises(_REJECTED):
        review_split.merge(sheet, root, merged)
    assert not merged.exists()


@pytest.mark.parametrize("part", ["reports", "grades", "both"])
def test_sibling_packets_cannot_be_swapped_even_when_all_marks_are_blank(split_batch, part):
    sheet, root, merged = split_batch
    for name in ["reports", "grades"] if part == "both" else [part]:
        a, b = (root / book / f"{name}.json" for book in ("r1", "r2"))
        left, right = a.read_bytes(), b.read_bytes()
        a.write_bytes(right)
        b.write_bytes(left)
    _expect_rejection(sheet, root, merged)


@pytest.mark.parametrize("source", ["original", "book"])
@pytest.mark.parametrize("field", ["question", "report"])
def test_unchanged_batch_id_does_not_authorize_altered_answers(split_batch, source, field):
    sheet, root, merged = split_batch
    target = (sheet if source == "original" else root / "r1") / "reports.json"
    packet = load(target)
    answer = next(iter(packet["answers"].values()))
    if field == "question":
        answer["question"] = "0" * 32
    else:
        answer["report"]["unexplained"].append("synthetic alteration")
    save(target, packet)
    _expect_rejection(sheet, root, merged)
    if source == "original":
        with pytest.raises(_REJECTED):
            review_split.split(sheet, merged.parent / "new-books")


@pytest.mark.parametrize("bad", ["missing", "foreign", "integer", "text", "duplicate", "batch"])
def test_exact_answer_keys_boolean_or_null_grades_and_correct_booklet_required(split_batch, bad):
    sheet, root, merged = split_batch
    path = root / "r1" / "grades.json"
    marks = load(path)
    ticket = next(iter(marks["grades"]))
    if bad == "missing":
        del marks["grades"][ticket]
    elif bad == "foreign":
        other = load(root / "r2" / "grades.json")
        marks["grades"][next(iter(other["grades"]))] = True
    elif bad == "batch":
        marks["batch"] = load(root / "r2" / "grades.json")["batch"]
    elif bad == "duplicate":
        # A permissive parser would silently keep the valid null and proceed.
        payload = json.dumps(marks).replace(f'"{ticket}": null', f'"{ticket}": true, "{ticket}": null')
        path.write_text(payload, encoding="utf8")
        _expect_rejection(sheet, root, merged)
        return
    else:
        marks["grades"][ticket] = 1 if bad == "integer" else "true"
    save(path, marks)
    _expect_rejection(sheet, root, merged)


@pytest.mark.parametrize("name", ["private.json", "r1/reports.json", "r2/grades.json"])
def test_missing_inputs_cannot_be_treated_as_null_grades(split_batch, name):
    sheet, root, merged = split_batch
    (root / name).unlink()
    _expect_rejection(sheet, root, merged)


def test_blank_grades_are_preserved_and_outputs_are_exclusive(split_batch):
    sheet, root, merged = split_batch
    review_split.merge(sheet, root, merged)
    assert load(merged) == load(sheet / "grades.json")
    merged.write_text("keep", encoding="utf8")
    with pytest.raises(_REJECTED):
        review_split.merge(sheet, root, merged)
    assert merged.read_text(encoding="utf8") == "keep"
    before = (root / "private.json").read_bytes()
    with pytest.raises(_REJECTED):
        review_split.split(sheet, root)
    assert (root / "private.json").read_bytes() == before


@pytest.mark.parametrize("invalid", [None, 1, [None], [{}], ["x"], []])
def test_rejects_malformed_slot_before_looking_up_reports(split_batch, invalid):
    sheet, root, merged = split_batch
    path = root / "private.json"
    data = load(path)
    data["slots"][0] = invalid
    save(path, data)
    with pytest.raises(ValueError):
        review_split.merge(sheet, root, merged)
    assert not merged.exists()


def test_two_reader_layout_counterbalances_the_changed_versions():
    groups = [{f"a{i}": "original", f"b{i}": "wording"} for i in range(6)]
    groups += [{f"c{i}": "original"} for i in range(14)]
    for _ in range(20):
        slots = review_split._allocate(groups)
        review_split._check(groups, slots)
        for codes in slots:
            assert len(codes) == 13
            assert sum(c.startswith("b") for c in codes) == 3
            assert sum(c.startswith("a") for c in codes) == 3
