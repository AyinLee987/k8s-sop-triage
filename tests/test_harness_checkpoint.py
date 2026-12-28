import shutil

import pytest

from scripts import harness_checkpoint as report


def test_generated_checkpoint_matches_checked_in_copy():
    assert report.checkpoint() == (report.ROOT / "HARNESS_CHECKPOINT.md").read_text(
        encoding="utf8"
    )


def test_corrupted_duplicate_cannot_silently_inflate_a_score(tmp_path):
    path = tmp_path / "HARNESS_ABLATION.csv"
    shutil.copyfile(report.ROOT / path.name, path)
    rows = path.read_text(encoding="utf8").splitlines()
    rows[1] = rows[2]
    path.write_text("\n".join(rows), encoding="utf8")
    with pytest.raises(ValueError, match="identity"):
        report.load(tmp_path, "HARNESS_ABLATION", ("case", "rep"), 6)
