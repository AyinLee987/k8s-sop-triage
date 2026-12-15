"""Publish a rebuilt SOP tree under the caller's output lock."""

from __future__ import annotations

import os
import re
import shutil
import stat
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path, PurePath, PureWindowsPath
from tempfile import mkdtemp
from uuid import uuid4

from triage.batch_journal import lock


def _check_spelling(path: PurePath) -> None:
    """Appending .log.json must identify the same library as the directory and lock."""
    if not path.name or ".." in path.parts:
        raise ValueError("expected a named reflection directory without parent traversal")
    if not isinstance(path, PureWindowsPath):
        return
    if bool(path.drive) != bool(path.root) or path.drive.startswith((r"\\?", r"\\.")):
        raise ValueError("unexpected Windows reflection path prefix")
    for part in path.parts[1 if path.anchor else 0:]:
        stem, _, ext = part.partition(".")
        if (
            part.endswith((" ", "."))
            or re.search(r'[\x00-\x1f<>:"|?*]', part)
            or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", stem.rstrip(" "), re.IGNORECASE)
            or (len(stem) <= 8 and len(ext) <= 3 and re.fullmatch(r".+~[0-9]+", stem))
        ):
            raise ValueError("ambiguous Windows reflection directory name")


def _resolved(path: Path) -> Path:
    # Check after the link walk. Windows also supports custom DOS aliases
    # without a tilde. WindowsPath comparison permits ordinary case differences.
    resolved = path.resolve()
    if isinstance(path, PureWindowsPath) and path.absolute() != resolved:
        raise ValueError("expected the long Windows reflection directory name")
    return resolved


def _plain(info: os.stat_result) -> bool:
    return not (
        stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _directory(path: Path, *, optional: bool = False) -> os.stat_result | None:
    # Inspect ancestors before resolving aliases. Even a broken link is not a
    # missing destination, and a junction may report an ordinary directory mode.
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if optional and ".." not in path.relative_to(part).parts:
                return None
            raise ValueError("missing reflection directory") from None
        if not _plain(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("expected an unlinked reflection directory")
    return info


def _scan(root: Path, device: int) -> None:
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            info = path.lstat()
            if not _plain(info) or info.st_dev != device:
                raise ValueError("unexpected link or mounted subtree in reflection directory")
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("expected an unlinked regular reflection file")


def validate_trees(base: Path, out: Path) -> None:
    """Validate without creating anything. The output and its parents may be absent."""
    _check_spelling(base)
    _check_spelling(out)
    src = _directory(base.absolute())
    old = _directory(out.absolute(), optional=True)
    base, out = _resolved(base), _resolved(out)
    if (
        out == out.parent
        or base.is_relative_to(out)
        or out.is_relative_to(base)
        or (old and os.path.samestat(src, old))
    ):
        raise ValueError("reflection directories must be disjoint")
    _scan(base, src.st_dev)
    if old:
        _scan(out, old.st_dev)


def _discard_stage(stage: Path, created: os.stat_result) -> None:
    # Never recursively remove an output, an archive or an unexpected replacement
    # for our scratch directory. Leave suspicious staging trees for inspection.
    try:
        if os.path.samestat(created, _directory(stage)):
            _scan(stage, created.st_dev)
            shutil.rmtree(stage)
    except (ValueError, OSError):
        pass


def publish_tree(base: Path, out: Path, build: Callable[[Path], None]) -> Path | None:
    """Build on the destination volume, returning the previous tree if there was one.

    Two directory renames are required when replacing an existing output. If a
    process stops between them, the previous-* sibling retains the original.
    """
    validate_trees(base, out)
    base, out = base.resolve(), out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    old = _directory(out, optional=True)
    stage = Path(mkdtemp(prefix=".reflection-build-", dir=out.parent))
    created = stage.lstat()
    try:
        shutil.copytree(base, stage, symlinks=True, dirs_exist_ok=True)
        _scan(stage, created.st_dev)
        build(stage)
        if not os.path.samestat(created, _directory(stage)):
            raise ValueError("reflection build directory changed")
        _scan(stage, created.st_dev)
        current = _directory(out, optional=True)
        if (current is None) != (old is None) or (old and not os.path.samestat(old, current)):
            raise ValueError("reflection output changed during build")
        archive = None
        if old:
            _scan(out, old.st_dev)
            archive = out.with_name(f"previous-{out.name}-{uuid4().hex}")
            if _directory(archive, optional=True):
                raise FileExistsError(archive)
            out.rename(archive)
        try:
            stage.rename(out)
        except BaseException:
            if archive:
                try:
                    if _directory(out, optional=True):
                        raise FileExistsError(out)
                    if not os.path.samestat(old, _directory(archive)):
                        raise ValueError("reflection archive changed")
                    archive.rename(out)
                except (ValueError, OSError) as exc:
                    raise RuntimeError(f"restore failed, previous tree retained at {archive}") from exc
            raise
        return archive
    except BaseException:
        _discard_stage(stage, created)
        raise


def ordinary_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not _plain(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("expected an unlinked regular reflection file")
    return True


@contextmanager
def exclusive(base: Path, out: Path):
    """One writer per output across learning and replay, including model calls."""
    validate_trees(base, out)
    target = out.absolute()
    name = f".reflect-{target.name}"
    ordinary_file(target.with_name(name + ".lock"))
    with lock(target.parent, name):
        validate_trees(base, out)
        yield
