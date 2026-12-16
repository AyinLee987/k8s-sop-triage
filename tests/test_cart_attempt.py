"""The retry fixture reports matched arrivals, not inferred method entries."""

import json

import pytest

from experiments.business import cart_attempt as attempt


def panel():
    cases = [
        ("ok", "S"),
        ("recover_one", "US"),
        ("recover_two", "UUS"),
        ("exhaust", "UUU"),
        ("committed", "U"),
        ("disabled", "U"),
        ("payment", "P"),
        ("payment_forced", "PPP"),
    ]
    rows = []
    for mode in ("unary", "stats"):
        for name, sequence in cases:
            n = len(sequence)
            outcomes = [{"U": "Unavailable", "P": "Unimplemented", "S": "OK"}[x] for x in sequence]
            entry = n if "P" not in sequence else 0
            rows.append(
                {
                    "Mode": mode,
                    "Case": name,
                    "Registry": "paymentservice" if not entry else "shippingservice",
                    "HTTP": 500 if sequence[-1] != "S" else 200,
                    "Attempts": outcomes,
                    "Previous": ["absent", "1", "2"][:n],
                    "Spans": list(outcomes) if mode == "stats" else [outcomes[-1]],
                    "SpanForArrival": [1, 2, 3][:n] if mode == "stats" else [1] * n,
                    "Admitted": entry,
                    "Entered": entry,
                }
            )
    return rows


def test_attempts_not_interchangeable_with_logical_requests():
    summary = attempt.measure(panel())["summary"]
    common = {
        "requests": 8,
        "final_errors": 5,
        "attempts": 15,
        "failed_attempts": 12,
        "failures_before_success": 3,
        "recovered_requests": 2,
        "entered": 11,
    }
    assert summary == {
        "unary": {**common, "client_spans": 8, "failed_spans": 5, "arrivals_lost_if_parent_deduplicated": 7},
        "stats": {**common, "client_spans": 15, "failed_spans": 12, "arrivals_lost_if_parent_deduplicated": 0},
    }


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (2, "SpanForArrival", [1, 2, 3]),
        (2, "Spans", ["Unavailable", "OK"]),
        (10, "SpanForArrival", [2, 1, 3]),
        (10, "Previous", ["0", "1", "2"]),
        (7, "Admitted", 3),
        (7, "Entered", 1),
        (6, "Registry", "shippingservice"),
        (6, "Attempts", ["Unimplemented"] * 3),
        (4, "HTTP", 200),
        (1, "traceparent", "raw"),
        (0, "Entered", True),
        (4, "Case", "disabled"),
        (11, "Spans", ["Unavailable"]),
        (9, "Previous", ["absent", "01"]),
    ],
)
def test_invalid_cross_layer_claims(index, field, value):
    rows = panel()
    rows[index][field] = value
    with pytest.raises(ValueError):
        attempt.measure(rows)


def test_exact_repeats_and_exclusive_output(monkeypatch, tmp_path):
    calls = []

    def run(source):
        calls.append(source)
        return panel()

    monkeypatch.setattr(attempt, "capture", run)
    out = tmp_path / "attempts.json"
    argv = ["--source", str(tmp_path), "--repeats", "3", "--out", str(out)]
    attempt.main(argv)
    assert calls == [tmp_path] * 3
    assert json.loads(out.read_bytes())["rows"] == panel()
    with pytest.raises(SystemExit):
        attempt.main(argv)


def test_no_file_when_attempt_count_changes(monkeypatch, tmp_path, capsys):
    rows = iter([panel(), panel()[:-1]])
    monkeypatch.setattr(attempt, "capture", lambda _: next(rows))
    out = tmp_path / "attempts.json"
    with pytest.raises(SystemExit):
        attempt.main(["--source", str(tmp_path), "--repeats", "2", "--out", str(out)])
    assert not out.exists()
    assert "Could not verify" in capsys.readouterr().err
