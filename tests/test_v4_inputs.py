"""Run entirely on synthetic Boutique definitions and manifests, without the scenario loaders."""

import json
import re
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from triage.boutique_noise import WORKLOADS, choose
from triage.v4_inputs import capture, job

AMBIENT = "boutique/ambient-v4.yaml"
BASE = "boutique/kubernetes-manifests-v0.10.3.yaml"
SHARED = "scenarios/noise/ops-scripts.yaml"
NOISE = {name: f"scenarios/noise/{filename}" for name, (filename, _) in WORKLOADS.items()}
DIGEST = re.compile(r"[0-9a-f]{64}")


def injector(sid):
    return f"scenarios/netem/injector-boutique-v4-{sid}.yaml"


def write_inputs(repo, *, network_ids=("S01",), noise=True):
    files = [AMBIENT, BASE, *(injector(sid) for sid in network_ids)]
    if noise:
        files.extend([SHARED, *NOISE.values()])
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"private-manifest {name}\n第二行\n".encode())


def case(sid="S01", *, network=True, **overrides):
    steps = [{"kubectl": ["apply", "-f", "{repo}/" + injector(sid)]}] if network else []
    return {
        "id": sid,
        "app": "boutique",
        "bank": 4,
        "pool": "learn",
        "symptom": "private-symptom",
        "answer": {"explanation": "private-grading"},
        "inject": steps,
        "reset": [],
        **overrides,
    }


def catalog():
    return [
        {"id": name, "description": "private-catalog"}
        for name in ("failing_job", "unrelated_rollout", "old_oomkill")
    ]


def _bind(repo, item, mode="none", entries=None):
    sid = item["id"]
    return capture(repo, {sid: item}, [sid], mode, entries)


def test_mixed_selection_only_binds_requested_boutique_v4_inputs(tmp_path):
    scenarios = {
        "X": case("X", app="lab"),
        "Y": case("Y", bank=3),
        "S01": case(bank="4"),
        "S02": case("S02"),
    }
    assert capture(tmp_path, scenarios, ["X", "Y"], "random", None) is None
    assert job(None, "X", []) is None
    write_inputs(tmp_path)  # S02 would require an injector we intentionally omit.
    bound = capture(tmp_path, scenarios, ["X", "S01", "Y"], "random", catalog())
    assert job(bound, "Y", []) is None
    assert set(bound) == {"cases", "noise"}
    assert set(bound["cases"]) == {"S01"}
    record = bound["cases"]["S01"]
    assert set(record) == {"definition", "manifests"}
    assert all(DIGEST.fullmatch(value) for value in record.values())
    assert [row["id"] for row in bound["noise"]] == ["failing_job", "old_oomkill"]
    for row in bound["noise"]:
        assert set(row) == {"id", "sha256"} and DIGEST.fullmatch(row["sha256"])
    assert DIGEST.fullmatch(job(bound, "S01", ["failing_job"]))
    assert "private-" not in json.dumps(bound)


def test_portable_across_roots_line_endings_and_mapping_order(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    write_inputs(left)
    write_inputs(right)
    for path in right.rglob("*.yaml"):
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    item = case(answer={"cause": "synthetic", "detail": 1})
    reordered = dict(reversed(item.items()))
    reordered["answer"] = dict(reversed(item["answer"].items()))
    assert _bind(left, item, "random", catalog()) == _bind(right, reordered, "random", catalog())


def test_same_id_preserves_types_and_step_order_in_definition(tmp_path):
    write_inputs(tmp_path)
    steps = [*case()["inject"], {"kubectl": ["get", "pods"]}]
    versions = [case(answer={"detail": value}, inject=steps) for value in (True, 1, "1")]
    versions.append(case(answer={"detail": 1}, inject=steps[::-1]))
    bindings = [_bind(tmp_path, item) for item in versions]
    assert len({b["cases"]["S01"]["definition"] for b in bindings}) == len(versions)
    assert len({job(b, "S01", []) for b in bindings}) == len(versions)


@pytest.mark.parametrize("field", ["inject", "reset"])
@pytest.mark.parametrize("filename", [AMBIENT, BASE, injector("S01")])
def test_manifests_bind_referenced_contents(tmp_path, field, filename):
    write_inputs(tmp_path)
    item = case(network=False, **{field: case()["inject"]})
    before = _bind(tmp_path, item)
    (tmp_path / filename).write_bytes(b"revision\n")
    after = _bind(tmp_path, item)
    assert before["cases"]["S01"]["definition"] == after["cases"]["S01"]["definition"]
    assert before["cases"]["S01"]["manifests"] != after["cases"]["S01"]["manifests"]
    assert job(before, "S01", []) != job(after, "S01", [])


def test_explicit_candidates_ignore_unused_noise_and_unreferenced_injector(tmp_path):
    write_inputs(tmp_path)
    item = case(network=False)
    before = _bind(tmp_path, item, "failing_job", catalog())
    assert [row["id"] for row in before["noise"]] == ["failing_job"]
    (tmp_path / injector("S01")).write_bytes(b"\xff")
    (tmp_path / NOISE["old_oomkill"]).unlink()
    assert _bind(tmp_path, item, "failing_job", catalog()) == before
    (tmp_path / SHARED).unlink()
    assert _bind(tmp_path, item)["noise"] == []


def test_random_population_order_matters_but_each_job_only_binds_its_draw(tmp_path):
    write_inputs(tmp_path)
    scenarios = {"S01": case(), "S02": case("S02", network=False)}
    entries = catalog()
    batch = capture(tmp_path, scenarios, ["S02", "S01"], "random", entries)
    reverse = _bind(tmp_path, case(), "random", entries[::-1])
    assert reverse["noise"] == batch["noise"][::-1]
    for actual in (
        ["old_oomkill"],
        ["failing_job"],
        ["old_oomkill", "failing_job"],
        choose("random", "S01", 1, entries, boutique=True),
    ):
        pilot = _bind(tmp_path, case(), ",".join(actual), entries)
        assert job(batch, "S01", actual) == job(pilot, "S01", actual) == job(reverse, "S01", actual)
    assert job(batch, "S01", ["failing_job"]) != job(batch, "S01", ["old_oomkill"])
    pair = ["old_oomkill", "failing_job"]
    assert job(batch, "S01", pair) != job(batch, "S01", pair[::-1])


def test_noise_files_impact_exactly_the_jobs_that_use_them(tmp_path):
    write_inputs(tmp_path)
    entries = catalog()
    batch = _bind(tmp_path, case(), "random", entries)
    (tmp_path / NOISE["old_oomkill"]).write_bytes(b"new workload")
    updated = _bind(tmp_path, case(), "random", entries)
    assert updated["noise"] != batch["noise"]
    assert job(batch, "S01", ["failing_job"]) == job(updated, "S01", ["failing_job"])
    assert job(batch, "S01", ["old_oomkill"]) != job(updated, "S01", ["old_oomkill"])
    (tmp_path / SHARED).write_bytes(b"new scripts")
    shared = _bind(tmp_path, case(), "random", entries)
    for row in shared["noise"]:
        draw = [row["id"]]
        assert job(updated, "S01", draw) != job(shared, "S01", draw)


def test_same_id_catalog_edits_are_scoped_to_selected_boutique_noise(tmp_path):
    write_inputs(tmp_path)
    entries = catalog()
    before = _bind(tmp_path, case(), "random", entries)
    entries[1]["description"] = "ignored lab-only entry"
    assert _bind(tmp_path, case(), "random", entries) == before
    entries[0]["description"] = "revised job"
    after = _bind(tmp_path, case(), "random", entries)
    assert job(before, "S01", ["failing_job"]) != job(after, "S01", ["failing_job"])
    assert job(before, "S01", ["old_oomkill"]) == job(after, "S01", ["old_oomkill"])


@pytest.mark.parametrize(
    "args",
    [
        ["apply", "-f"],
        ["apply", "--filename=private-unrecognized.yaml"],
        ["apply", "-f", 1],
        ["apply", "-f", "{repo}/" + injector("S02")],
        ["apply", "-f", "{repo}/scenarios/netem/../netem/injector-boutique-v4-S01.yaml"],
        ["apply", "-f", "{repo}/" + AMBIENT],
    ],
)
def test_rejects_unrecognized_or_incomplete_references_even_when_files_exist(tmp_path, args):
    write_inputs(tmp_path, network_ids=("S01", "S02"))
    with pytest.raises(ValueError):
        _bind(tmp_path, case(reset=[{"kubectl": args}]))


@pytest.mark.parametrize("filename", [AMBIENT, BASE, injector("S01"), SHARED, *NOISE.values()])
def test_missing_selected_input_is_a_configuration_error(tmp_path, filename):
    write_inputs(tmp_path)
    (tmp_path / filename).unlink()
    with pytest.raises(ValueError):
        _bind(tmp_path, case(), "random", catalog())


@pytest.mark.parametrize(
    "linked",
    [
        "boutique",
        BASE,
        "scenarios",
        "scenarios/netem",
        injector("S01"),
        "scenarios/noise",
        SHARED,
        NOISE["failing_job"],
    ],
)
@pytest.mark.parametrize("junction", [False, True])
def test_rejects_links_in_selected_paths(tmp_path, monkeypatch, linked, junction):
    write_inputs(tmp_path)
    target = tmp_path / linked
    original = Path.lstat

    def metadata(path):
        if path != target:
            return original(path)
        # Simulate both metadata forms without requiring link privileges on Windows.
        return SimpleNamespace(
            st_mode=original(path).st_mode if junction else stat.S_IFLNK,
            st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT if junction else 0,
        )

    monkeypatch.setattr(Path, "lstat", metadata)
    with pytest.raises(ValueError):
        _bind(tmp_path, case(), "random", catalog())


def test_rejects_unavailable_noise(tmp_path):
    write_inputs(tmp_path)
    with pytest.raises(ValueError):
        _bind(tmp_path, case(), "random", None)
    with pytest.raises(ValueError):
        _bind(tmp_path, case(), "unrelated_rollout", catalog())
    with pytest.raises(ValueError):
        _bind(tmp_path, case(), "random", catalog() * 2)
    bound = _bind(tmp_path, case(), "failing_job", catalog())
    for actual in ([], ["old_oomkill"], ["failing_job", "failing_job"]):
        with pytest.raises(ValueError):
            job(bound, "S01", actual)


def test_rejects_bad_ids_and_non_json_definitions(tmp_path):
    write_inputs(tmp_path)
    for sid, item in (
        ("S01", case("S02", network=False)),
        ("../S01", case("../S01", network=False)),
        ("S01", case(answer={"nested": [{1: "alias"}]})),
        ("S01", case(answer={"count": float("nan")})),
    ):
        with pytest.raises(ValueError):
            capture(tmp_path, {sid: item}, [sid], "none", None)


def test_job_rejects_partial_or_unredacted_binding(tmp_path):
    write_inputs(tmp_path)
    binding = _bind(tmp_path, case(), "random", catalog())
    for malformed in (
        {**binding, "answer": "private-grading"},
        {**binding, "cases": {"S01": {"definition": "a" * 64}}},
        {**binding, "noise": binding["noise"] * 2},
        {**binding, "noise": [{"id": "failing_job", "sha256": "not-a-digest"}]},
    ):
        with pytest.raises(ValueError):
            job(malformed, "S01", ["failing_job"])


@pytest.mark.parametrize("bank", ["04", 4.0, 4.1, 5])
def test_coerced_bank_cannot_skip_binding(tmp_path, bank):
    write_inputs(tmp_path)
    with pytest.raises(ValueError):
        _bind(tmp_path, case(bank=bank))


def test_serialized_noise_requires_known_id(tmp_path):
    write_inputs(tmp_path)
    binding = _bind(tmp_path, case(), "random", catalog())
    binding["noise"][0]["id"] = "other"
    with pytest.raises(ValueError):
        job(binding, "S01", ["other"])


def test_generated_kubectl_arguments_without_external_files(tmp_path):
    write_inputs(tmp_path, network_ids=(), noise=False)
    steps = [
        {"kubectl": ["-n", "{ns}", "wait", "--for=condition=Ready", "pod/synthetic"]},
        {"sleep": 2},
        {"kubectl": ["-n", "{ns}", "set", "env", "deployment/synthetic", "EXAMPLE-"]},
    ]
    assert _bind(tmp_path, case(inject=steps))["cases"]["S01"]
