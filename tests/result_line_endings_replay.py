"""Stream HEAD from Git without extracting files. Compare both checkouts to the stored blobs."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from scripts import review_queue_audit, trajectory_cost


def _blobs():
    raw = subprocess.check_output(["git", "ls-tree", "-r", "-z", "HEAD", "--", "results"])
    files = {}
    for line in raw.rstrip(b"\0").split(b"\0"):
        meta, path = line.split(b"\t", 1)
        mode, kind, digest = meta.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("expected only regular result files")
        files[path.decode()] = digest.decode()
    return files


def _audit(mode, blobs, cohort):
    seen, changed, manifest = set(), set(), {}
    args = ["git", "-c", "core.autocrlf=" + mode, "archive", "--format=tar", "HEAD", "--", "results"]
    with subprocess.Popen(args, stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout, mode="r|", bufsize=1024 * 1024) as archive:
            for member in archive:
                if member.isdir():
                    continue
                name = member.name
                if not member.isfile() or name in seen or name not in blobs:
                    raise ValueError("unexpected archive member")
                seen.add(name)
                # Git blob ids include a size header. The review manifest hashes the contents alone.
                algorithm = {40: "sha1", 64: "sha256"}[len(blobs[name])]
                git_hash = hashlib.new(algorithm, f"blob {member.size}\0".encode(), usedforsecurity=False)
                sha = hashlib.sha256() if name in cohort else None
                with archive.extractfile(member) as file:
                    while block := file.read(1024 * 1024):
                        git_hash.update(block)
                        if sha:
                            sha.update(block)
                if git_hash.hexdigest() != blobs[name]:
                    changed.add(name)
                if sha:
                    manifest[cohort[name]] = sha.hexdigest()
        # Drain the final tar padding before waiting for the subprocess.
        process.stdout.read()
        if process.wait() or seen != blobs.keys() or manifest.keys() != set(cohort.values()):
            raise ValueError("incomplete archive")
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    return {
        "files": len(seen),
        "different_from_git": len(changed),
        "review_files": len(manifest),
        "review_different": len(changed & cohort.keys()),
        "review_manifest_matches": hashlib.sha256(payload).hexdigest() == review_queue_audit._MANIFEST,
    }


def report():
    blobs = _blobs()
    cohort = {
        **{f"results/holmes_batch/v4-learn-S0/{name}": name for name in (*trajectory_cost.FILES, "runs.jsonl")},
        **{f"results/grading/v4-learn/{name}": name for name in ("grades_final.json", "blind_key.json")},
    }
    return {mode: _audit(mode, blobs, cohort) for mode in ("false", "true")}


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
