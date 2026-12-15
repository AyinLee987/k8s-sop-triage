"""All directories and dotenv inputs here are synthetic."""
import os
import stat
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from triage.experiment_identity import identity, model_name


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(os, "environ", {})


def test_model_matches_pilot_precedence_without_importing_other_settings(tmp_path):
    before = dict(os.environ)
    assert model_name(tmp_path) == "deepseek-flash"
    dotenv = tmp_path / ".env"
    dotenv.write_bytes(b'# LLM_MODEL=comment\nOTHER=ignored\nLLM_MODEL = "example=v2"\r\nLLM_MODEL=second\n')
    assert model_name(tmp_path) == "example=v2"
    assert os.environ == before
    os.environ["LLM_MODEL"] = "overridden"
    dotenv.unlink()
    dotenv.mkdir()  # even an unusable file must not be opened when a process override exists
    assert model_name(tmp_path) == "overridden"
    assert os.environ == {**before, "LLM_MODEL": "overridden"}


def test_empty_selection_never_hashes_an_inherited_library(tmp_path):
    os.environ["CUSTOM_SKILL_PATHS"] = "absent"
    assert identity(tmp_path, "", "model") == {
        "model_sha256": sha256(b"model").hexdigest(),
        "skill_sha256": sha256(b"").hexdigest(),
    }


def test_portable_digest_binds_contents_names_and_directory_precedence(tmp_path):
    for folder in ("left", "right"):
        repo = tmp_path / folder
        for child in (["z", "A"] if folder == "left" else ["A", "z"]):
            skill = repo / "bundle" / child
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_bytes(b"sample\nbody" if folder == "left" else b"sample\r\nbody")
        (repo / "extra").mkdir()
        (repo / "extra/SKILL.md").write_bytes(b"root")
    repo = tmp_path / "left"
    before = identity(repo, "bundle,extra", "model")
    assert before == identity(tmp_path / "right", "bundle,extra", "model")
    assert before["skill_sha256"] != identity(repo, "extra,bundle", "model")["skill_sha256"]
    assert before["skill_sha256"] == identity(repo, "bundle,extra", "other")["skill_sha256"]
    (repo / "bundle/z/unrelated.bin").write_bytes(b"\xff")
    (repo / "bundle/z/nested").mkdir()
    (repo / "bundle/z/nested/SKILL.md").write_bytes(b"outside loader depth")
    assert before == identity(repo, "bundle,extra", "model")
    (repo / "extra/SKILL.md").write_bytes(b"edit")
    assert before["skill_sha256"] != identity(repo, "bundle,extra", "model")["skill_sha256"]
    (repo / "extra/SKILL.md").write_bytes(b"root")
    (repo / "bundle/z").rename(repo / "bundle/renamed")
    assert before != identity(repo, "bundle,extra", "model")


def test_missing_or_escaping_directories_are_rejected(tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo/file").touch()
    for path in ("missing", "file", "../repo", str(tmp_path)):
        with pytest.raises(ValueError):
            identity(tmp_path / "repo", path, "model")


@pytest.mark.parametrize("linked", ["bundle", "bundle/sub", "bundle/sub/a", "bundle/sub/a/SKILL.md"])
@pytest.mark.parametrize("junction", [False, True])
def test_refuses_links_at_each_walk_step(tmp_path, monkeypatch, linked, junction):
    target = tmp_path / linked
    skill = tmp_path / "bundle/sub/a"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(b"sample")
    original = Path.lstat

    def metadata(path):
        if path != target:
            return original(path)
        # Windows link creation can require admin rights. Exercise both native metadata forms.
        return SimpleNamespace(
            st_mode=original(path).st_mode if junction else stat.S_IFLNK,
            st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT if junction else 0,
        )

    monkeypatch.setattr(Path, "lstat", metadata)
    with pytest.raises(ValueError, match="link"):
        identity(tmp_path, "bundle/sub", "model")
