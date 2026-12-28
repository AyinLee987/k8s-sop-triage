import json
import shutil

import pytest

from scripts import harness_checkpoint as report


def test_generated_checkpoint_matches_checked_in_copy():
    assert report.checkpoint() == (report.ROOT / "HARNESS_CHECKPOINT.md").read_text(
        encoding="utf8"
    )


def test_cluster_summary_needs_both_probe_and_client_evidence(tmp_path):
    path = tmp_path / "CART_LIVENESS.json"
    for key in ("calls", "samples"):
        data = json.loads((report.ROOT / path.name).read_text(encoding="utf8"))
        if key == "calls":
            data[key][72]["reads"] = 0
        else:
            data[key][1]["ordinary_ok"] = False
        path.write_text(json.dumps(data), encoding="utf8")
        with pytest.raises(ValueError):
            report.cluster_observation(tmp_path)


def test_corrupted_duplicate_cannot_silently_inflate_a_score(tmp_path):
    path = tmp_path / "HARNESS_ABLATION.csv"
    shutil.copyfile(report.ROOT / path.name, path)
    rows = path.read_text(encoding="utf8").splitlines()
    rows[1] = rows[2]
    path.write_text("\n".join(rows), encoding="utf8")
    with pytest.raises(ValueError, match="identity"):
        report.load(tmp_path, "HARNESS_ABLATION", ("case", "rep"), 6)


def test_nested_times_need_an_independent_wait_marker(tmp_path):
    source = report.ROOT / "NESTED_PROBE.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    dest = tmp_path / source.name
    dest.write_text(json.dumps(data), encoding="utf-8")
    summary = report.recommendation_observation(tmp_path)
    assert "32/32" in summary and "241.6" in summary
    data["batch"]["data"][5]["marks"].clear()
    dest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        report.recommendation_observation(tmp_path)


def test_cart_checkpoint_checks_timing_agreement(tmp_path):
    for filename in (
        "PAIRED_CART_PRIORITY.json",
        "CART_PRIORITY_TRIAL.json",
        "CART_TRACE_TRIAL.json",
    ):
        shutil.copyfile(report.ROOT / filename, tmp_path / filename)
    assert "18/30" in report.cart_priority(tmp_path)
    ledger = tmp_path / "CART_TRACE_TRIAL.json"
    data = json.loads(ledger.read_text(encoding="utf8"))
    data[0]["rows"][1][2][-2] = 400_000_000
    ledger.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="recheck client"):
        report.cart_priority(tmp_path)


def test_recovery_checkpoint_requires_intact_comparisons(tmp_path):
    for filename in ("CART_TRACE_HANDOFF.csv", "RECOVERY_ROUTES.json"):
        shutil.copyfile(report.ROOT / filename, tmp_path / filename)
    summary = report.recovery_observation(tmp_path)
    assert "20 个会话" in summary and "1/3" in summary and "2/3" in summary
    ledger = tmp_path / "RECOVERY_ROUTES.json"
    data = json.loads(ledger.read_text(encoding="utf8"))
    data["two_lines"]["main"]["preselect"]["current_retained"] = True
    ledger.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="two-line"):
        report.recovery_observation(tmp_path)


@pytest.mark.parametrize(
    ("field", "value"), [("choice", "native"), ("first", "YY"), ("review", "??")]
)
def test_restart_checkpoint_checks_selection_and_review(tmp_path, field, value):
    path = tmp_path / "RESTART_SELFCHECK.json"
    shutil.copyfile(report.ROOT / path.name, path)
    summary = report.restart_observation(tmp_path)
    assert "8 个双容器 Pod" in summary and "各 16/16" in summary
    assert "32 张减至 16 张" in summary
    rows = json.loads(path.read_text(encoding="utf8"))
    row = next(r for r in rows if r["start"] == "first")
    row[field] = value
    path.write_text(json.dumps(rows), encoding="utf8")
    with pytest.raises(ValueError, match="restart handoffs"):
        report.restart_observation(tmp_path)


@pytest.mark.parametrize("fault", ["probe", "link", "marker"])
def test_catalog_checkpoint_requires_paired_and_independent_clocks(tmp_path, fault):
    path = tmp_path / "CATALOG_BOUNDARY.json"
    shutil.copyfile(report.ROOT / path.name, path)
    summary = report.catalog_observation(tmp_path)
    assert "36 次健康检查" in summary and "42/72" in summary and "72/72" in summary
    data = json.loads(path.read_text(encoding="utf8"))
    group = next(g for g in data["groups"] if g["mode"] == "relay")
    method = "Check" if fault == "probe" else "ListProducts"
    row = next(r for r in group["rows"] if r["group"] and r["method"] == method)
    if fault == "probe":
        row["elapsed"] = 80_000_000
    elif fault == "link":
        row["spans"][0]["parent"] += 1
    else:
        row["post"] = 0
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="catalog timing"):
        report.catalog_observation(tmp_path)
