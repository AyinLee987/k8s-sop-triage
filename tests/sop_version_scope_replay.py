"""Substitute one file's bytes per trial. Never load scenario content or real run inputs."""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from triage import runner

COMMON = (
    "triage/pod_images.py",
    "triage/pod_events.py",
    "triage/lifecycle.py",
    "triage/generator.py",
    "triage/boutique.py",
    "triage/boutique_noise.py",
)
PROFILES = {
    "matrix": (),
    "dry": ("scripts/dry_run_llm.py", "tests/fake_cluster.py", "triage/dry_cost.py"),
    "dose": ("triage/experiments/overfit.py", "experiments/badcases.yaml", "triage/dry_cost.py"),
    "dose_fake": (
        "triage/experiments/overfit.py",
        "experiments/badcases.yaml",
        "triage/dry_cost.py",
        "tests/fake_cluster.py",
    ),
}
TRACKED = ("triage/agents/worker_sampling.py", "triage/llm.py", "triage/tools.py")
SKIP = ("triage/report.py", "scripts/pod_metrics.py", "triage/experiments/dose_report.py")


def sample(profile, change=None):
    def content(path):
        relative = path.relative_to(runner.REPO).as_posix()
        return (relative + (" edit" if relative == change else "")).encode()

    with patch.object(Path, "read_bytes", content):
        return (
            runner.versions(profile=profile)
            if "profile" in inspect.signature(runner.versions).parameters
            else runner.versions()
        )


def report():
    out = {}
    extras = set().union(*PROFILES.values())
    for profile, specific in PROFILES.items():
        original = sample(profile)

        def changed(name, original=original, profile=profile):
            new = sample(profile, name)
            return [key for key in original.keys() | new.keys() if original.get(key) != new.get(key)]

        required = COMMON + specific
        excluded = (*SKIP, *sorted(extras - set(specific)))
        out[profile] = {
            "required": len(required),
            "matched": sum(changed(path) == [path] for path in required),
            "controls": sum(changed(path) == [path] for path in TRACKED),
            "unrelated": len(excluded),
            "unchanged": sum(not changed(path) for path in excluded),
        }
    return out


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
