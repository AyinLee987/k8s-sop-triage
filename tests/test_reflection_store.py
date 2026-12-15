"""Exercise directory replacement and restoration using only temporary fixtures."""

import os
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from triage import reflection_store as store


@pytest.fixture
def trees(tmp_path):
    base, out = tmp_path / "source" / "base", tmp_path / "library" / "published"
    for root, text in ((base, b"base"), (out, b"old")):
        (root / "topic").mkdir(parents=True)
        (root / "topic" / "SKILL.md").write_bytes(text)
    (out / "extra").write_bytes(b"old only")
    return base, out


def read(root):
    return (root / "topic" / "SKILL.md").read_bytes()


def test_publish_archives_every_prior_tree_and_keeps_source_separate(trees):
    base, out = trees
    log = out.with_suffix(".log.json")
    log.write_bytes(b"unrelated")

    def build(stage):
        assert stage.parent == out.parent and stage not in (base, out)
        assert read(stage) == b"base" and not (stage / "extra").exists()
        (stage / "topic" / "SKILL.md").write_bytes(b"built")
        assert read(base) == b"base" and read(out) == b"old"

    first = store.publish_tree(base, out, build)
    assert first.parent == out.parent and first.name.startswith("previous-")
    assert read(first) == b"old" and (first / "extra").read_bytes() == b"old only"
    assert read(out) == b"built" and not (out / "extra").exists()
    second = store.publish_tree(base, out, lambda stage: None)
    assert second != first and read(first) == b"old" and read(second) == b"built"
    assert read(out) == read(base) == b"base"
    assert log.read_bytes() == b"unrelated"
    assert set(out.parent.iterdir()) == {first, second, out, log}


def test_missing_destination_and_parents_are_optional(trees, tmp_path):
    base, _ = trees
    out = tmp_path / "absent" / "new"
    store.validate_trees(base, out)
    assert not out.parent.exists()
    assert store.publish_tree(base, out, lambda stage: None) is None
    assert read(out) == read(base) and list(out.parent.iterdir()) == [out]


def test_disjoint_plain_directories_are_required_before_build(trees):
    base, out = trees
    for src, dst in (
        (base, base), (base, base.parent), (base, base / "topic"), (base, base / "new"),
        (base, base / "topic" / ".."), (base, out / "extra"), (base, out / "extra" / "new"),
        (out / "extra", base), (base.parent / "missing", out),
    ):
        with pytest.raises(ValueError):
            store.publish_tree(src, dst, lambda _: pytest.fail("unexpected build"))
    assert read(base) == b"base" and read(out) == b"old"
    assert not (base / "new").exists()


@pytest.mark.parametrize("side", ["base", "out"])
def test_parent_alias_refused_before_lock_or_build(trees, side):
    base, out = trees
    target = base if side == "base" else out
    alias = target / "topic" / ".."
    assert alias.samefile(target)
    paths = (alias, out) if side == "base" else (base, alias)
    with pytest.raises(ValueError), store.exclusive(*paths):
        pytest.fail("parent path bypassed preflight")
    with pytest.raises(ValueError):
        store.publish_tree(*paths, lambda stage: pytest.fail("attempted build"))
    assert list(out.parent.iterdir()) == [out] and read(out) == b"old"


@pytest.mark.parametrize("part", [
    "out.", "out ", "out . ", "CON", "nul.md", "PRN .txt", "AUX", "COM1", "LPT².abc",
    "CONIN$", "conout$", "x:extra", "x*name", "bad\x01name", "LIBRAR~1", "Name~123.B",
])
def test_windows_components_checked_even_in_missing_parents(part):
    # Exercise Windows spelling rules on Unix CI too, without making filesystem calls.
    for path in (PureWindowsPath("C:/tmp/" + part), PureWindowsPath("C:/tmp/" + part + "/lib.B")):
        with pytest.raises(ValueError):
            store._check_spelling(path)
    store._check_spelling(PurePosixPath("tmp") / part)


@pytest.mark.parametrize("name", [r"C:relative", r"\rooted", r"\\?\C:\out", r"\\.\C:\out"])
def test_windows_device_and_partially_qualified_paths_are_not_library_names(name):
    with pytest.raises(ValueError):
        store._check_spelling(PureWindowsPath(name))


def test_dotted_absolute_directory_is_unchanged_and_uses_the_full_lock_name(trees):
    base, old = trees
    out = old.with_name("lib.B")
    log = out.with_name("lib.B.log.json")
    log.write_bytes(b"prior")
    with store.exclusive(base, out):
        assert out.with_name(".reflect-lib.B.lock").is_file()
        assert store.publish_tree(base, out, lambda stage: None) is None
    assert read(out) == b"base" and log.read_bytes() == b"prior" and read(old) == b"old"


@pytest.mark.skipif(os.name != "nt", reason="requires Windows path normalization")
@pytest.mark.parametrize("suffix", [".", " "])
def test_windows_alias_resolves_to_existing_tree_but_would_pick_another_log(trees, suffix):
    base, out = trees
    log = out.with_name(out.name + ".log.json")
    log.write_bytes(b"prior")
    for target in (base, out):
        alias = target.with_name(target.name + suffix)
        assert target.samefile(alias)
        paths = (alias, out) if target == base else (base, alias)
        with pytest.raises(ValueError), store.exclusive(*paths):
            pytest.fail("unexpected lock acquisition")
    assert set(out.parent.iterdir()) == {out, log} and log.read_bytes() == b"prior"


@pytest.mark.skipif(os.name != "nt", reason="requires NTFS short-name support")
def test_windows_existing_short_name_is_never_a_second_writer(trees):
    import ctypes

    base, out = trees
    result = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(out), result, len(result))
    if not size or size >= len(result) or Path(result.value).name == out.name:
        pytest.skip("no DOS alias on this volume")
    alias = out.with_name(Path(result.value).name)
    assert alias.samefile(out)
    with pytest.raises(ValueError), store.exclusive(base, alias):
        pytest.fail("short alias accepted")
    assert list(out.parent.iterdir()) == [out]


@pytest.mark.skipif(os.name != "nt", reason="requires WindowsPath comparison")
def test_windows_nonstandard_short_alias_vs_ordinary_case_difference(trees, monkeypatch):
    base, out = trees
    resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p: out.with_name("custom-long-name") if p == out else resolve(p))
    with pytest.raises(ValueError, match="long Windows"):
        store.validate_trees(base, out)
    monkeypatch.setattr(Path, "resolve", lambda p: out.with_name(out.name.upper()) if p == out else resolve(p))
    store.validate_trees(base, out)


@pytest.mark.parametrize("root", ["base", "out"])
@pytest.mark.parametrize("location", ["ancestor", "root", "nested", "file"])
@pytest.mark.parametrize("junction", [False, True])
def test_links_and_windows_reparse_points_at_every_depth(trees, monkeypatch, root, location, junction):
    base, out = trees
    folder = base if root == "base" else out
    target = {"ancestor": folder.parent, "root": folder, "nested": folder / "topic",
              "file": folder / "topic" / "SKILL.md"}[location]
    original = Path.lstat

    def lstat(path):
        if path != target:
            return original(path)
        # Windows CI accounts cannot always create links. Simulate each native form.
        return SimpleNamespace(st_mode=original(path).st_mode if junction else stat.S_IFLNK,
                               st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT if junction else 0)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError):
        store.validate_trees(base, out)


def test_rejects_non_regular_files_without_opening_them(trees, monkeypatch):
    base, out = trees
    original = Path.lstat
    target = out / "extra"
    fifo = SimpleNamespace(st_mode=stat.S_IFIFO, st_dev=target.stat().st_dev)
    monkeypatch.setattr(Path, "lstat", lambda p: fifo if p == target else original(p))
    with pytest.raises(ValueError):
        store.validate_trees(base, out)


@pytest.mark.parametrize("where", ["base", "out", "build"])
def test_hardlinks_are_refused_before_or_after_build(trees, tmp_path, where):
    base, out = trees
    external = tmp_path / "external"
    external.write_bytes(b"untouched")

    def link(directory):
        (directory / "link").hardlink_to(external)

    if where != "build":
        link(base if where == "base" else out)
    with pytest.raises(ValueError):
        store.publish_tree(base, out, link if where == "build" else lambda _: pytest.fail("unexpected build"))
    assert external.read_bytes() == b"untouched" and read(out) == b"old"
    assert not list(out.parent.glob("previous-*"))


def test_build_failure_preserves_original_and_removes_only_own_stage(trees):
    base, out = trees
    other = out.parent / ".reflection-build-unrelated"
    other.mkdir()

    def fail(stage):
        (stage / "new").write_bytes(b"partial")
        raise RuntimeError("invalid change")

    with pytest.raises(RuntimeError, match="invalid change"):
        store.publish_tree(base, out, fail)
    assert set(out.parent.iterdir()) == {out, other}
    assert read(out) == b"old" and read(base) == b"base"


@pytest.mark.parametrize("failure", ["archive", "install", "restore"])
def test_rename_errors_restore_or_keep_original_archive(trees, monkeypatch, failure):
    base, out = trees
    original = Path.rename

    def rename(path, target):
        if (failure == "archive" and path == out) or (failure != "archive" and path.name.startswith(".reflection-build-")):
            raise OSError("cannot rename")
        if failure == "restore" and path.name.startswith("previous-"):
            raise OSError("cannot roll back")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", rename)
    if failure == "restore":
        with pytest.raises(RuntimeError, match="previous-"):
            store.publish_tree(base, out, lambda _: None)
        old, = out.parent.iterdir()
        assert old.name.startswith("previous-") and not out.exists() and read(old) == b"old"
    else:
        with pytest.raises(OSError, match="cannot rename"):
            store.publish_tree(base, out, lambda _: None)
        assert list(out.parent.iterdir()) == [out] and read(out) == b"old"
    assert read(base) == b"base"


def test_failed_install_never_overwrites_an_unexpected_new_target(trees, monkeypatch):
    base, out = trees
    original = Path.rename

    def rename(path, target):
        if path.name.startswith(".reflection-build-"):
            out.mkdir()
            raise OSError("destination in use")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(RuntimeError, match="previous-"):
        store.publish_tree(base, out, lambda _: None)
    old, = out.parent.glob("previous-*")
    assert read(old) == b"old" and out.is_dir() and not list(out.iterdir())


@pytest.mark.parametrize("replace", ["stage", "output"])
def test_unexpected_directory_swaps_are_neither_published_nor_deleted(trees, tmp_path, replace):
    base, out = trees
    original = tmp_path / "original"
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "data").write_bytes(b"keep")
    changed = []

    def swap(stage):
        target = stage if replace == "stage" else out
        target.rename(original)
        foreign.rename(target)
        changed.append(target)

    with pytest.raises(ValueError, match="changed"):
        store.publish_tree(base, out, swap)
    assert (changed[0] / "data").read_bytes() == b"keep"
    assert read(out if replace == "stage" else original) == b"old"
    assert not list(out.parent.glob("previous-*"))
