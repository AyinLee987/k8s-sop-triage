"""Synthetic coverage, action alignment, and handoff-receipt checks."""

import csv
import hashlib
import json

import pytest

from scripts import shift_access as access

RUN = next(iter(access.s.FOCUS))
ARMS = ("default", "append", "version")
KEY = RUN, "default"
HEAD = ("run", "arm", "trial", "event", "a_check", "b_check")


def data():
    return {
        (RUN, arm): {
            "note": f"先核对第{i}项。再看汇总。",
            "event": hashlib.sha256(arm.encode()).hexdigest(),
        }
        for i, arm in enumerate(ARMS)
    }


def vote(**changes):
    return {
        "cover": "all",
        "gap": "ok",
        "split": True,
        "alt": False,
        "quote": "核对",
        "reason": "本页有对应记录",
        **changes,
    }


@pytest.mark.parametrize(
    ("a", "b", "same", "expected"),
    [
        (vote(), vote(), True, (1, 1, 1, 1)),
        (vote(), vote(), False, (0, 0, 0, 0)),
        (vote(), vote(split=False), True, (1, 0, 0, 0)),
        (vote(), vote(cover="part", gap="grain"), True, (0, 1, 0, 0)),
        (vote(split=False), vote(cover="none", gap="outside"), True, (0, 0, 0, 0)),
        (vote(split=False, alt=True), vote(alt=False), True, (1, 0, 0, 0)),
        (vote(split=False, alt=True), vote(alt=True), True, (1, 0, 0, 1)),
        (vote(alt=True), vote(alt=True), False, (0, 0, 0, 1)),
    ],
)
def test_same_first_action_and_alternative_are_separate(a, b, same, expected):
    row = access.join(KEY, "digest", 0, a, b, same)
    assert row[-5:] == (int(same), *expected)
    assert len(row) == len(access.COLUMNS)
    with pytest.raises(ValueError, match="identity"):
        access.join(KEY, "digest", 0, a, b, int(same))


@pytest.mark.parametrize(
    "bad",
    [
        {"cover": "other"},
        {"gap": "unknown"},
        {"gap": "grain"},
        {"cover": "part"},
        {"cover": "none", "gap": "vague"},
        {"cover": "vague", "gap": "vague"},
        {"cover": "absent", "gap": "absent", "split": False, "alt": True},
        {"split": 1},
        {"alt": 0},
        {"quote": ""},
        {"quote": "另一稿"},
        {"reason": "  "},
    ],
)
def test_invalid_reading(bad):
    with pytest.raises(ValueError, match="invalid reading"):
        access.validate(vote(**bad), "请核对。")


def test_no_action_and_uncertain_granularity_are_distinct():
    access.validate(
        vote(cover="absent", gap="absent", quote="", split=False), "暂无行动"
    )
    access.validate(vote(cover="vague", gap="vague", split=False), "核对")
    for gap in ("field", "mixed", "outside", "grain"):
        access.validate(vote(cover="part", gap=gap), "核对")


def test_selected_requires_all_noncopy_first_handoffs(monkeypatch):
    trial = {(run, arm): dict(data()[KEY]) for run in access.s.FOCUS for arm in ARMS}
    trial[RUN, "copy"] = None
    monkeypatch.setattr(
        access.s, "materials", lambda base, papers, i: trial if i == 1 else {}
    )
    actual = access.selected(None, None)
    assert len(actual) == 21 and (RUN, "copy") not in actual
    for broken in (None, {"note": "", "event": "hash"}, {"note": "交班", "event": ""}):
        trial[KEY] = broken
        with pytest.raises(ValueError, match="incomplete"):
            access.selected(None, None)
    del trial[KEY]
    with pytest.raises(ValueError, match="incomplete"):
        access.selected(None, None)


def prior_rows():
    return [
        [run, arm, 1, d["event"], int(arm != "append"), int(arm != "version")]
        for (run, arm), d in data().items()
    ]


def save_prior(tmp_path, rows):
    path = tmp_path / "prior.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        csv.writer(fp).writerows([HEAD, *rows])
    return path


@pytest.mark.parametrize(
    "fault", ["hash", "empty", "wrong_arm", "duplicate", "missing", "check"]
)
def test_prior_requires_matching_receipts(tmp_path, fault):
    rows = prior_rows()
    if fault == "hash":
        rows[0][3] = rows[1][3]
    elif fault == "empty":
        rows[0][3] = ""
    elif fault == "wrong_arm":
        rows[0][1] = "bogus"
    elif fault == "duplicate":
        rows.append(rows[0])
    elif fault == "missing":
        rows.pop()
    else:
        rows[0][-1] = "True"
    with pytest.raises(ValueError):
        access.earlier(save_prior(tmp_path, rows), data())


def save_votes(base, reader, items):
    path = base / reader / "votes.jsonl"
    path.write_text(
        "".join(json.dumps(item) + "\n" for item in items), encoding="utf-8-sig"
    )


def ballots(reader):
    return [
        vote(id=row["id"], quote=row["text"].split("。")[0])
        for row in reversed(access.packet(data(), reader))
    ]


@pytest.mark.parametrize(
    "fault", ["duplicate", "missing", "unknown", "swapped", "packet"]
)
def test_reject_incomplete_or_crossed_votes(tmp_path, fault):
    access.pack(tmp_path, data())
    items = ballots("A")
    if fault == "duplicate":
        items.append(items[0])
    elif fault == "missing":
        items.pop()
    elif fault == "unknown":
        items[0]["id"] = "00"
    elif fault == "swapped":
        items[0]["quote"], items[1]["quote"] = items[1]["quote"], items[0]["quote"]
    else:
        (tmp_path / "A" / "notes.json").write_text("[]", encoding="utf8")
    save_votes(tmp_path, "A", items)
    with pytest.raises(ValueError):
        access.read(tmp_path, data(), "A")


def test_out_of_order_votes_link_to_first_trial_without_publishing_quotes(tmp_path):
    sample = data()
    access.pack(tmp_path, sample)
    for reader in "AB":
        save_votes(tmp_path, reader, ballots(reader))
        mapped = access.read(tmp_path, sample, reader)
        assert all(mapped[k]["quote"] in d["note"] for k, d in sample.items())
    history = [
        *reversed(prior_rows()),
        [RUN, "copy", 1, "", 0, 0],
        [RUN, "default", 2, "other", 0, 0],
    ]
    path = save_prior(tmp_path, history)
    same = {k: k == KEY for k in sample}
    header, *rows = access.rows(tmp_path, sample, path, same)
    assert header == access.COLUMNS
    assert len(rows) == len(sample)
    for row in rows:
        entry = dict(zip(header, row, strict=True))
        k = entry["run"], entry["arm"]
        assert entry["event"] == sample[k]["event"]
        assert entry["prior"] == entry["both"] == int(k == KEY)
        assert "核对" not in str(row) and "本页" not in str(row)
    del same[KEY]
    with pytest.raises(ValueError, match="action review"):
        list(access.rows(tmp_path, sample, path, same))
