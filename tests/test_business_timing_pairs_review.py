"""Mixed-delay review freezes the lookup transcripts before accessing any private files."""

import json

import pytest
from test_business_timing_pairs_capture import manifest

from experiments.business import timing_pairs as pairs
from experiments.business import timing_pairs_capture as capture
from experiments.business import timing_pairs_review as review


def test_controls_open_only_after_all_decisions(tmp_path, monkeypatch):
    root = tmp_path / "run"
    capture.export(manifest(), root)
    expected = pairs.design()["groups"]
    reads = []
    original_read = review.read_response
    original_investigate = pairs.investigate
    decisions = []

    def read(path):
        if path.parent.name == "local":
            assert len(decisions) == 22 * len(pairs.PLANS)
        reads.append(path.parent.name)
        return original_read(path)

    def investigate(initial, query, plan):
        assert set(initial) == set(pairs.PAGES["initial"])
        assert "local" not in reads
        decisions.append(plan)
        return original_investigate(initial, query, plan)

    monkeypatch.setattr(review, "read_response", read)
    monkeypatch.setattr(pairs, "investigate", investigate)
    result = review.replay(root)
    assert reads == ["tasks"] * 22 + ["local"] * 2
    assert result["groups"] == expected
    assert sorted(result["ambiguous"].values()) == [2, 2, 2]
    assert "native" not in result
    assert "商城自带追踪" not in review.render(result)
    for answers in result["decisions"].values():
        assert set(answers) == set(review.LABELS)
        for answer in answers.values():
            assert list(answer) == ["decision", "stop", "steps"]
            assert all(set(s) == {"page", "long", "remaining"} for s in answer["steps"])


@pytest.mark.parametrize(
    "bad",
    [
        "hidden",
        "extra",
        "missing",
        "residual",
        "partial",
        "protocol",
        "count",
        "manifest",
        "timing",
        "spurious_otel",
        "missing_otel",
        "duplicate",
        "empty",
    ],
)
def test_reject_stale_or_leaking_evidence(tmp_path, bad):
    root = tmp_path / "run"
    capture.export(manifest(), root)
    path = next((root / "tasks").iterdir())
    private = root / "local"
    summary = private / "summary.json"
    if bad in ("hidden", "residual", "partial"):
        pages = review.read_response(path)
        if bad == "hidden":
            pages["target"] = "handler"
        if bad == "residual":
            page = pages["residual"]
            page["rpc_uncovered"] = "short" if page["rpc_uncovered"] == "long" else "long"
        if bad == "partial":
            pages["initial"].pop("handler")
        path.write_text(json.dumps(pages))
    elif bad == "missing":
        path.unlink()
    elif bad == "extra":
        path.with_name("answer.json").write_bytes(path.read_bytes())
    elif bad == "empty":
        for p in path.parent.iterdir():
            p.unlink()
    elif bad == "duplicate":
        path.write_bytes(b'{"initial":{},"initial":{}}')
    elif bad == "spurious_otel":
        (private / "otel.json").write_text("{}")
    elif bad == "timing":
        measurements = private / "measurements.json"
        rows = review.read_response(measurements)
        first = next(iter(rows.values()))["sample"]["client"]
        first["rpc_us"] += 1
        first["total_us"] += 1
        measurements.write_text(json.dumps(rows))
    else:
        d = review.read_response(summary)
        d.update(
            {
                "protocol": {"protocol": "old"},
                "count": {"conditions": 22.0},
                "manifest": {"controls_sha256": "f" * 64},
                "missing_otel": {"otel_sha256": "f" * 64},
            }[bad]
        )
        summary.write_text(json.dumps(d))
    with pytest.raises(ValueError):
        review.replay(root)


def test_native_breakdown_uses_only_labeled_orders_after_decisions(tmp_path):
    rows = manifest()
    durations = dict.fromkeys(["place_client", "place_server", "charge_client"], 450_000)
    trace = {
        "unit": "nanoseconds",
        "paired_orders": 66,
        "spans": 198,
        "tickets": {key: {"sample": durations, "recovery": durations} for key in rows},
    }
    capture.export(rows, tmp_path / "run", trace)
    result = review.replay(tmp_path / "run")
    assert result["groups"] == pairs.design()["groups"]
    assert len(result["native"]["patterns"]) == 1
    assert "| 短 / 短 / 短 | 22 | 22 |" in review.render(result)
