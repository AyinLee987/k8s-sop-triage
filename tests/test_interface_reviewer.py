"""Synthetic reports only. No archives, CLI calls or external services."""

import pytest

from scripts import interface_reviewer as review

READING = "网卡丢包为0"
EXCLUSION = "因此排除网络抖动"
BODY = f"记录\n\n{READING}，{EXCLUSION}。"
YES = {
    "use": "yes",
    "reading": READING,
    "exclusion": EXCLUSION,
    "reason": "原文明确关联。",
}
NONE = (-1, -1)


def test_scope_only_adds_the_note():
    plain = review.prompt(BODY, "plain")
    assert plain == review.TASK + review.OUTPUT + BODY
    assert (
        review.prompt(BODY, "scope") == review.TASK + review.NOTE + review.OUTPUT + BODY
    )
    assert review.NOTE and review.NOTE not in plain
    with pytest.raises(ValueError):
        review.prompt(BODY, "other")
    with pytest.raises(ValueError):
        review.prompt("FL01-r2", "scope")


def test_unique_literal_quote_and_limit():
    text = "甲" * 150
    assert review.quote("前" + text + "后", text) == (1, 151)
    for value in ("前" + text, "甲", "异文", "", " "):
        assert review.quote("前" + text + " 后", value) == NONE
    assert review.quote("丢包0丢包0丢包0", "丢包0丢包0") == NONE


def test_ordered_fields_require_their_own_anchors(monkeypatch):
    left = BODY.index(READING)
    right = BODY.index(EXCLUSION)
    read = (left, left + len(READING))
    exclude = (right, right + len(EXCLUSION))
    monkeypatch.setattr(review, "ANCHORS", {"paired": (read, exclude)})
    assert review.extract(BODY, YES) == ("yes", read, exclude)

    def grade(**changes):
        return review.score("paired", *review.extract(BODY, YES | changes))

    assert grade() == "both"
    assert grade(reading=BODY, exclusion=BODY) == "both"
    assert grade(reading=READING[1:]) == "partial"
    assert grade(exclusion=EXCLUSION[:-1]) == "partial"
    assert grade(reading=EXCLUSION, exclusion=READING) == "off"
    assert grade(reading="", exclusion="改写") == "off"
    assert grade(use="no", reading="", exclusion="") == "miss"
    assert grade(use="unclear", reading="", exclusion="") == "unclear"


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        YES | {"use": "no"},
        YES | {"use": "unclear"},
        YES | {"reading": 0},
        YES | {"reason": "  "},
        YES | {"use": "maybe"},
        YES | {"extra": 1},
    ],
)
def test_invalid_replies(bad):
    with pytest.raises(ValueError):
        review.extract(BODY, bad)


def test_abstention_and_dispute_do_not_count_as_negative_or_missing():
    for use, label in (("yes", "extra"), ("no", "quiet"), ("unclear", "unclear")):
        assert review.score("negative", use, NONE, NONE) == label
        assert review.score(review.DISPUTED, use, NONE, NONE) == "disputed"
    assert review.score(review.DISPUTED, "missing", NONE, NONE) == "missing"
    rows = [{"score": "both"}, {"score": "disputed"}] + [{"score": "quiet"}] * 22
    assert review.good(rows)
    assert not review.good(rows[:-1])
    for label in ("missing", "unclear", "partial", "miss", "off", "extra"):
        assert not review.good([*rows[:-1], {"score": label}])


def test_baseline_only_detects_cooccurrence():
    split = READING + "\n \t\n" + EXCLUSION
    local = "错误为零，仍不能排除网络问题。"
    assert review.paragraph(split) == NONE
    assert review.paragraph(BODY + "\n\n" + local) == (4, len(BODY))
    rows = {row["run"]: row for row in review.simple({"split": split, "local": local})}
    assert (rows["split"]["term"], rows["split"]["score"]) == (1, "quiet")
    assert (rows["local"]["term"], rows["local"]["score"]) == (0, "extra")
    for field in ("read", "exclude"):
        assert (rows["local"][field + "_start"], rows["local"][field + "_stop"]) == (
            0,
            len(local),
        )


def test_public_ledger_recomputes_scope_and_pair_coverage():
    import csv
    from collections import Counter

    with review.claims.OUTPUT.with_name("INTERFACE_REVIEW.csv").open(
        encoding="utf8", newline=""
    ) as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        assert tuple(reader.fieldnames) == review.COLUMNS
    assert len(rows) == len({(r["run"], r["arm"]) for r in rows}) == 72
    assert len({r["event_sha256"] for r in rows if r["event_sha256"]}) == 48
    by_arm = {}
    for row in rows:
        arm, key = row["arm"], row["run"]
        evidence, decision = [
            (int(row[p + "_start"]), int(row[p + "_stop"])) for p in ("read", "exclude")
        ]
        if arm != "paragraph":
            assert len(row["event_sha256"]) == 64
            assert all(
                (a, b) == NONE or 0 <= a < b <= a + 150 for a, b in (evidence, decision)
            )
        label = review.score(key, row["use"], evidence, decision)
        assert label == row["score"]
        by_arm.setdefault(arm, {})[key] = label
    assert list(by_arm["plain"]) == list(by_arm["scope"]) == list(by_arm["paragraph"])
    assert Counter(by_arm["paragraph"].values()) == {
        "both": 5,
        "off": 2,
        "extra": 8,
        "quiet": 8,
        "disputed": 1,
    }
    assert Counter(by_arm["plain"].values()) == {
        "both": 5,
        "partial": 2,
        "quiet": 16,
        "disputed": 1,
    }
    assert by_arm["scope"] == by_arm["plain"] | {"FL05-r3": "partial"}
