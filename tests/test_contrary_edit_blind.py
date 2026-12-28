"""The public edit audit must not expose the before/after text."""

import json

import pytest

from scripts import contrary_edit_blind as study


def collected():
    raw = {
        "original": "private",
        "changes": [{"root": 0, "field": "cause", "new": "proposal"}],
    }
    item = ("run", "direct", 1, "edited", 1, study.digest(raw))
    return [(item, raw)] * 23


def mark(folder, reader, **change):
    row = {"id": "01", "harm": False, "why": "assessment", "changes": ["F"]} | change
    (folder / reader / "votes.jsonl").write_text(
        json.dumps(row) + "\n", encoding="utf8"
    )


def test_same_edit_rated_once_but_accounted_per_run(tmp_path):
    rows = collected()
    root = tmp_path / "readings"
    study.pack(rows, root)
    mark(root, "A")
    mark(root, "B", changes=["L"])
    result = list(study.public(rows, root))
    assert len(result) == 23
    assert result[0][-5:] == ("0.cause", "F", "L", 0, 0)
    assert not any(v in str(result) for v in ("private", "proposal", "assessment"))


@pytest.mark.parametrize(
    "patch",
    [{"changes": []}, {"changes": ["H"]}, {"changes": "L"}, {"why": "  "}, {"harm": 1}],
)
def test_bad_vote(tmp_path, patch):
    rows = collected()
    root = tmp_path / "readings"
    study.pack(rows, root)
    mark(root, "A", **patch)
    with pytest.raises(ValueError):
        study.bind(rows, root, "A")


def test_public_policies_keep_detection_cost_and_separate_disputed_material():
    import csv

    from scripts import contrary_review as previous

    with (previous.c.ROOT / "CONTRARY_EDIT.csv").open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len({r["event_sha256"] for r in rows}) == len(rows) == 23
    direct = [r for r in rows if r["arm"] == "direct"]
    screened = [r for r in direct if r["screened"] == "1"]
    linked = [r for r in rows if r["arm"] == "linked"]
    assert len(direct) == len({r["run"] for r in direct}) == 20
    with (previous.c.ROOT / "CONTRARY_REVIEW.csv").open(
        encoding="utf8", newline=""
    ) as f:
        earlier = list(csv.DictReader(f))
    assert (
        {r["run"] for r in screened}
        == {r["run"] for r in linked}
        == {r["run"] for r in earlier if r["score"] != "empty"}
    )
    detection = sum({r["event_sha256"]: int(r["tokens"]) for r in earlier}.values())
    refs = {
        (k, i, ref[1])
        for (k, i, _), ref in previous.reference().items()
        if ref[0] in ("A", "B")
    }
    assert len(refs) == 3
    for part, count, tokens in (
        (direct, 7, 328653),
        (screened, 3, 380165),
        (linked, 2, 380892),
    ):
        resolved = set()
        changed = [r for r in part if r["state"] == "edited"]
        assert len(changed) == count
        assert (
            sum(int(r["tokens"]) for r in part) + (0 if part is direct else detection)
            == tokens
        )
        for row in changed:
            assert row["harm_a"] == row["harm_b"] == "0"
            for name, a, b in zip(
                row["changed_fields"].split("|"),
                row["reader_a"],
                row["reader_b"],
                strict=True,
            ):
                pos, field = name.split(".", 1)
                if a == b == "F":
                    resolved.add((row["run"], int(pos), field))
        assert refs <= resolved


def test_article_integrity(tmp_path):
    rows = collected()
    root = tmp_path / "readings"
    study.pack(rows, root)
    mark(root, "A")
    (root / "A" / "01.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="changed"):
        study.bind(rows, root, "A")
