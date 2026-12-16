"""Fake .NET output only. The independent store trial runs in the offline acceptance job."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from experiments.business import cart_write_outcome as lab

SINGLE = ("case", "status", "reads", "writes", "commits", "initial", "observed", "cached", "repeated")
OVERLAP = (
    "target_first",
    "target_status",
    "peer_status",
    "reads",
    "writes",
    "commits",
    "initial",
    "observed",
    "cached",
    "target_commits",
    "peer_commits",
)
FAIL = "FailedPrecondition"


@pytest.fixture
def rows():
    return {
        "single": [
            dict(zip(SINGLE, row, strict=True))
            for row in (
                ("read_failed", FAIL, 1, 0, 0, 2, 2, 2, 4),
                ("before_set", FAIL, 1, 1, 0, 2, 2, 2, 4),
                ("after_set", FAIL, 1, 1, 1, 2, 4, 4, 6),
                ("success", "OK", 1, 1, 1, 2, 4, 4, 6),
            )
        ],
        "overlap": [
            dict(zip(OVERLAP, row, strict=True))
            for row in (
                (True, FAIL, FAIL, 2, 2, 1, 2, 4, 4, 0, 1),
                (True, FAIL, FAIL, 2, 2, 1, 2, 4, 4, 1, 0),
                (False, FAIL, FAIL, 2, 2, 1, 2, 4, 4, 0, 1),
                (False, FAIL, FAIL, 2, 2, 1, 2, 4, 4, 1, 0),
            )
        ],
    }


def encode(rows):
    return b"CART_WRITE_OUTCOME=" + json.dumps(rows).encode() + b"\r\n"


def test_canonical_order_preserves_original_input(rows):
    shuffled = {k: [dict(reversed(r.items())) for r in v[::-1]] for k, v in reversed(rows.items())}
    ordered = lab.validate(encode(shuffled))
    assert ordered == rows and list(ordered) == ["single", "overlap"]
    assert tuple(ordered["single"][0]) == SINGLE
    assert tuple(ordered["overlap"][0]) == OVERLAP
    before = deepcopy(ordered)
    result = lab.compare(ordered)
    assert [r["readback_only"]["target_committed"] for r in result["isolated"]] == [False, False, True, True]
    assert [r["public"]["target_first"] for r in result["paired"]] == [True, False]
    for pair in result["paired"]:
        assert set(pair["public"]) == set(OVERLAP[:-2])
        assert pair["aggregate_review"]["target_committed"] is None
        assert pair["aggregate_review"]["next_check"] == "matched_commit"
        assert [x["target_committed"] for x in pair["with_attempt_evidence"]] == [False, True]
    assert before == ordered


def test_public_decision_never_sees_the_hidden_assignment(rows, monkeypatch):
    calls = []
    inspect = lab.review

    def audit(**kw):
        calls.append(kw)
        return inspect(**kw)

    monkeypatch.setattr(lab, "review", audit)
    lab.compare(rows)
    iso = [c for c in calls if c["attempts"] == 1]
    assert len(iso) == 4
    assert all(set(c) == {"complete", "attempts", "initial", "added", "observed"} for c in iso)
    shared = [c for c in calls if c["attempts"] == 2 and "target_commits" not in c]
    assert (
        shared == [{"complete": True, "attempts": 2, "initial": 2, "added": 2, "observed": 4, "commits": 1}] * 2
    )


@pytest.mark.parametrize(
    "group,key", [("single", key) for key in SINGLE] + [("overlap", key) for key in OVERLAP]
)
def test_exact_types_or_status_required(group, key, rows):
    row = rows[group][-1]
    value = row[key]
    row[key] = int(value) if type(value) is bool else (float(value) if type(value) is int else "other")
    with pytest.raises(ValueError):
        lab.validate(encode(rows))


@pytest.mark.parametrize(
    "group,field,value",
    [
        ("single", "writes", 1),
        ("single", "commits", 1),
        ("single", "observed", 4),
        ("single", "cached", 4),
        ("single", "repeated", 6),
        ("single", "case", "before_set"),
        ("overlap", "target_first", False),
        ("overlap", "target_status", "OK"),
        ("overlap", "peer_status", "OK"),
        ("overlap", "target_commits", 1),
        ("overlap", "peer_commits", 0),
        ("overlap", "commits", 0),
        ("overlap", "observed", 6),
        ("overlap", "cached", 2),
        ("overlap", "detail", "PRIVATE"),
    ],
)
def test_no_semantic_drift(group, field, value, rows):
    rows[group][0][field] = value
    with pytest.raises(ValueError):
        lab.validate(encode(rows))


def test_prefix_and_completeness(rows):
    body = encode(rows)
    invalid = [
        b"",
        body + body,
        body.split(b"=", 1)[1],
        b"log\n" + body,
        body.replace(b"=", b"==", 1),
        body.replace(b'"reads": 1', b'"reads": 1,"reads": 1', 1),
        body.replace(b'"reads": 1', b'"reads": NaN', 1),
        encode({"single": rows["single"]}),
        encode(dict(rows, extra=None)),
    ]
    for k, values in rows.items():
        for subset in (values[:3], values + values[:1], values[:-1] + values[:1], None):
            invalid.append(encode({**rows, k: subset}))
    for broken in invalid:
        with pytest.raises(ValueError):
            lab.validate(broken)


@pytest.fixture
def fake_lab(rows, monkeypatch, tmp_path):
    def fake_copy(directory, source):
        assert source == tmp_path.resolve() and directory != source
        (directory / lab.upstream.CART).mkdir(parents=True)

    monkeypatch.setattr(lab.upstream, "copy_sources", fake_copy)
    attempts = []

    def check(directory):
        attempts.append(directory)
        runner = directory / lab.upstream.CART / "Program.cs"
        template = Path(lab.__file__).parent / "overlay" / "CartWriteOutcome.cs"
        assert runner.read_bytes() == template.read_bytes()
        return encode(rows)

    monkeypatch.setattr(lab.cart_ordering, "run_checks", check)
    return attempts


def test_cli_runs_independently_and_never_replaces(tmp_path, rows, fake_lab, capsys):
    out = tmp_path / "summary"
    args = ["--source", str(tmp_path), "--out", str(out), "--repeats", "3"]
    assert lab.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {"runs": 3, "isolated": 4, "matched_pairs": 2}
    saved = out.read_bytes()
    assert json.loads(saved)["observations"] == rows
    with pytest.raises(SystemExit):
        lab.main(args)
    assert out.read_bytes() == saved
    assert len(set(fake_lab)) == len(fake_lab) == 3
    assert all(not path.exists() for path in fake_lab)


@pytest.mark.parametrize(
    "error", [RuntimeError("PRIVATE"), OSError("PRIVATE"), subprocess.TimeoutExpired("PRIVATE", 1)]
)
def test_no_cache_log_or_partial_result(tmp_path, fake_lab, monkeypatch, capsys, error):
    out = tmp_path / "report"

    def broken(_):
        raise error

    monkeypatch.setattr(lab.cart_ordering, "run_checks", broken)
    with pytest.raises(SystemExit) as exc:
        lab.main(["--source", str(tmp_path), "--out", str(out)])
    messages = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not messages.out
    assert "PRIVATE" not in messages.err and str(tmp_path) not in messages.err


def test_repeats_fail_closed(rows, monkeypatch, tmp_path):
    changed = deepcopy(rows)
    changed["overlap"][-1]["target_first"] = 0
    sources = iter((rows, changed))
    monkeypatch.setattr(lab, "capture", lambda _: next(sources))
    for invalid in (True, 1.0, 0, 21, None):
        with pytest.raises(ValueError):
            lab.run(tmp_path, invalid)
    with pytest.raises(ValueError):
        lab.run(tmp_path, 2)
    with pytest.raises(StopIteration):
        next(sources)
