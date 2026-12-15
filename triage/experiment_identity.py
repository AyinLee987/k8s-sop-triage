"""Fingerprint the selected Holmes model and on-disk custom skills without loading any other settings."""
from __future__ import annotations

import os
import stat
from hashlib import sha256
from pathlib import Path


def _mode(path: Path) -> int:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("experiment identity does not follow links")
    return info.st_mode


def model_name(repo: Path) -> str:
    """Match runner.load_dotenv's first-assignment rule, without changing the process environment."""
    if "LLM_MODEL" in os.environ:
        return os.environ["LLM_MODEL"]
    path = repo / ".env"
    mode = _mode(path)
    if mode:
        if not stat.S_ISREG(mode):
            raise ValueError("expected a regular configuration file")
        with path.open("rb") as stream:
            for line in stream:
                key, sep, value = line.partition(b"=")
                if sep and key.strip() == b"LLM_MODEL":
                    return value.decode("utf-8").strip().strip('"')
    return "deepseek-flash"


def identity(repo: Path, skills: str, model: str) -> dict:
    """Hash directories in CLI order, and their SKILL.md text in portable path order."""
    repo = repo.absolute()
    digest = sha256()
    for name in filter(None, skills.split(",")):
        relative = (repo / name).relative_to(repo)
        if ".." in relative.parts or not stat.S_ISDIR(_mode(repo)):
            raise ValueError("expected a skill directory within the repository")
        folder = repo
        for part in relative.parts:
            folder /= part
            if not stat.S_ISDIR(_mode(folder)):
                raise ValueError("missing skill directory")
        digest.update(b"dir\0" + relative.as_posix().encode() + b"\0")
        # Holmes 27c623e scans the configured directory and its immediate children.
        children = sorted((p for p in folder.iterdir() if stat.S_ISDIR(_mode(p))), key=lambda p: p.name)
        for parent in [folder, *children]:
            path = parent / "SKILL.md"
            mode = _mode(path)
            if not mode:
                continue
            if not stat.S_ISREG(mode):
                raise ValueError("expected a regular SKILL.md")
            text = path.read_text(encoding="utf-8")
            digest.update(b"file\0" + path.relative_to(folder).as_posix().encode() + b"\0")
            digest.update(sha256(text.encode()).digest())
    return {"model_sha256": sha256(model.encode()).hexdigest(), "skill_sha256": digest.hexdigest()}
