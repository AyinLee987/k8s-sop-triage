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
