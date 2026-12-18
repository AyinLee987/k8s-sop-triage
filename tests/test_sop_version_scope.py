"""Run provenance follows the selected diagnosis, simulation and dose inputs."""

import ast
import hashlib
from unittest.mock import patch

import pytest
from sop_version_scope_replay import COMMON, PROFILES, SKIP, TRACKED, sample

from triage import runner


@pytest.mark.parametrize("profile", PROFILES)
def test_version_keys_come_from_selected_run_inputs(profile):
    values = sample(profile)
    for path in (*COMMON, *TRACKED, *PROFILES[profile]):
        assert values[path] == hashlib.sha256(path.encode()).hexdigest()[:12]
        assert (runner.REPO / path).is_file()
    assert not (set(SKIP) & values.keys())
    assert values.keys() & set().union(*PROFILES.values()) == set(PROFILES[profile])


@pytest.mark.parametrize(
    "profile,path", [(profile, path) for profile, paths in PROFILES.items() for path in (*paths, *COMMON)]
)
def test_one_changed_input_changes_just_its_version(profile, path):
    original = sample(profile)
    changed = sample(profile, path)
    assert original.keys() == changed.keys()
    assert [key for key in original if original[key] != changed[key]] == [path]


def test_static_module_imports_under_the_diagnosis_entrypoint_are_tracked():
    # Only top-level imports under the package. Reporting-only lazy imports do not run during diagnosis.
    versions = sample("matrix")
    pending = ["triage/runner.py"]
    seen = set()
    while pending:
        file = pending.pop()
        if file in seen:
            continue
        assert file in versions
        seen.add(file)
        for node in ast.parse((runner.REPO / file).read_text(encoding="utf8")).body:
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{n.name}" for n in node.names)]
            elif isinstance(node, ast.Import):
                names = [n.name for n in node.names]
            else:
                continue
            for name in names:
                if name.startswith("triage."):
                    prefix = name.replace(".", "/")
                    pending.extend(
                        p for p in (prefix + ".py", prefix + "/__init__.py") if (runner.REPO / p).is_file()
                    )
    assert {"triage/pod_images.py", "triage/pod_events.py", "triage/agents/worker_sampling.py"} <= seen


@pytest.mark.parametrize("extra,profile", [(None, "matrix"), ({"experiment": "overfit"}, "dose")])
def test_real_matrix_selects_its_entrypoint_before_any_cluster_step(extra, profile, tmp_path):
    calls = []
    with patch.object(runner, "versions", lambda *, profile="matrix": calls.append(profile) or {}):
        assert (
            runner.run_matrix(
                None, [], [], 0, None, None, "empty", tmp_path / "offline.json", extra_record=extra
            )
            == 0
        )
    assert calls == [profile]


def test_unknown_version_scope_does_not_fall_back_to_shared_files():
    with pytest.raises(ValueError):
        runner.versions(profile="unknown")
