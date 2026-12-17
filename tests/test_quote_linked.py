"""Shape controls only. Offline rows cannot establish a request-to-receiver link."""

import json
from copy import deepcopy

import pytest
from test_cart_filter import lines
from test_cart_returns import rows

from experiments.business import quote_linked as lab


def _set(page, i, **fields):
    page[i] = json.dumps({**json.loads(page[i]), **fields}, sort_keys=True, separators=(",", ":"))


def panel():
    observed = rows()
    old = lines()
    _set(old, 14, error=observed[0]["error"])
    for i in (3, 7, 11, 15, 18):
        _set(old, i, **{"http.resp.bytes": 1010 + i})
    failed = old.copy()
    for i in (3, 7, 11, 15):
        _set(failed, i, **{"http.resp.bytes": 1040 + i})
    success = failed[:12] + failed[16:] * 2
    for i in range(12, 18):
        _set(
            success,
            i,
            **{
                "http.req.id": "example-4" if i < 15 else "example-5",
                "timestamp": json.loads(failed[i])["timestamp"],
            },
        )
    return [
        {"lines": (failed if row["http"] == 500 else success).copy(), "observation": row} for row in observed
    ], old


def test_two_rounds_export_counts_without_private_identity_or_trial_labels(monkeypatch, tmp_path):
    sample, old = panel()
    before = deepcopy((sample, old))
    lab._validate(sample[::-1], old)
    assert before == (sample, old)
    calls = []

    def fresh(path):
        calls.append(path)
        return deepcopy(sample)

    monkeypatch.setattr(lab, "capture", fresh)
    out = tmp_path / "report.json"
    argv = ["--source", str(tmp_path), "--out", str(out), "--repeats", "2"]
    lab.main(argv)
    assert calls == [tmp_path, tmp_path]
    assert json.loads(out.read_text(encoding="utf8")) == {
        "version": 1,
        "synthetic": True,
        "revision": lab.upstream.REVISION,
        "repeats": 2,
        "per_round": {
            "bound_quotes": 7,
            "cart_requests": 35,
            "failures": 6,
            "distinct_failure_pages": 1,
            "lines_per_failure": 19,
            "lines_per_success": 18,
        },
    }
    with pytest.raises(SystemExit):
        lab.main(argv)
    assert len(calls) == 2


@pytest.mark.parametrize("size", [None, False, True, 0, -1, 1.0, "11"])
@pytest.mark.parametrize("older", [True, False])
def test_only_strict_positive_lengths_can_differ_across_harnesses(size, older):
    sample, old = panel()
    for page in [old] if older else [r["lines"] for r in sample[:-1]]:
        _set(page, 15, **{"http.resp.bytes": size})
    with pytest.raises(ValueError):
        lab._validate(sample, old)


@pytest.mark.parametrize(
    "index,field,value",
    [
        (3, "http.resp.took_ms", 4.0),
        (7, "session", "other"),
        (11, "timestamp", "changed"),
        (15, "http.resp.status", 500.0),
        (18, "http.resp.bytes", 123),
        (14, "error", "unrelated"),
        (14, "http.req.id", "example-3"),
    ],
)
def test_old_compatibility_does_not_ignore_other_differences(index, field, value):
    sample, old = panel()
    _set(old, index, **{field: value})
    with pytest.raises(ValueError):
        lab._validate(sample, old)


@pytest.mark.parametrize(
    "bad",
    [
        "success",
        "duplicate",
        "one_size",
        "wrong_status",
        "reorder",
        "extra",
        "tap",
        "attempt",
        "short",
        "empty_error",
    ],
)
def test_joint_panels_require_complete_rows_and_exact_failed_tapes(bad):
    sample, old = panel()
    if bad == "success":
        _set(sample[-1]["lines"], 14, **{"http.resp.status": 500})
    elif bad == "duplicate":
        sample[0] = sample[1]
    elif bad == "one_size":
        _set(sample[3]["lines"], 15, **{"http.resp.bytes": 5555})
    elif bad == "wrong_status":
        sample[3]["observation"]["method_return"] = "OK"
    elif bad == "reorder":
        sample[3]["lines"].reverse()
    elif bad == "extra":
        sample[3]["identity"] = "private"
    elif bad == "tap":
        sample[3]["observation"]["tap"] = True
    elif bad == "attempt":
        seq = sample[3]["observation"]["rpcs"]
        seq.append(seq[-1])
    elif bad == "short":
        sample[-1]["lines"].pop()
    else:
        for row in sample[:-1]:
            _set(row["lines"], 14, error="")
        _set(old, 14, error="")
    with pytest.raises(ValueError):
        lab._validate(sample, old)


def test_equal_summary_does_not_hide_drift_between_runs(monkeypatch):
    sample, _ = panel()
    other = deepcopy(sample)
    for row in other[:-1]:
        _set(row["lines"], 15, **{"http.resp.bytes": 77})
    calls = iter([sample, other])
    monkeypatch.setattr(lab, "capture", lambda _: next(calls))
    with pytest.raises(ValueError):
        lab.run(None, 2)
