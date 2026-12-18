"""Compare Git's text conversions with the exact input bytes used in experiment versions.

Run from the checkout under test. Reads HEAD via git archive without creating a checkout or writing files.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from triage.runner import versions


def report():
    names = ("matrix", "dry", "dose", "dose_fake")
    profiles = {key: set(versions(profile=key)) for key in names}
    inputs = set.union(*profiles.values())
    prompts = {f.relative_to(Path.cwd()).as_posix() for f in (Path.cwd() / "holmes/skills").rglob("SKILL.md")}
    wanted = inputs | prompts

    def export(mode):
        archive = subprocess.check_output(
            [
                "git",
                "-c",
                "core.autocrlf=" + mode,
                "archive",
                "--format=tar",
                "HEAD",
                "--",
                "holmes/skills",
                *sorted(inputs),
            ]
        )
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as stream:
            digests = {
                entry.name: hashlib.sha256(stream.extractfile(entry).read()).digest()
                for entry in stream
                if entry.isfile() and entry.name in wanted
            }
        if digests.keys() != wanted:
            raise ValueError("run from a checkout whose experiment inputs are tracked at HEAD")
        return digests

    original, converted = export("false"), export("true")
    changed = {name for name in wanted if original[name] != converted[name]}

    def count(group):
        return {"files": len(group), "different": len(group & changed)}

    return {
        "inputs": count(inputs),
        "prompts": count(prompts),
        "profiles": {profile: count(paths) for profile, paths in profiles.items()},
    }


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
