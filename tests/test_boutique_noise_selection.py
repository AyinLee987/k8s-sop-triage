"""Offline noise policy tests. Only the public noise catalog and synthetic scenario objects are used."""

import random
import sys

import pytest
import test_batch_plan
import test_pilot_sample

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage.batch_journal import Journal

lab = test_batch_plan.lab
run = test_pilot_sample.run
BOUTIQUE = ("failing_job", "old_oomkill")
ROLLOUT = "unrelated_rollout"
VERSION = "boutique_noise_version"


def _legacy(sid, rep):
    population = [*BOUTIQUE, ROLLOUT]
    rng = random.Random(f"{sid}#{rep}")
    return sorted(rng.sample(population, rng.randint(1, len(population))))


def test_lab_draws_match_the_original_catalog_order_and_seed():
    draws = []
    for rep in range(1, 25):
        expected = _legacy("X", rep)
        assert batch.pick_noise("random", "X", rep) == expected
        assert batch.pick_noise("random", "X", rep, boutique=False) == expected
        draws.extend(expected)
    assert ROLLOUT in draws


def test_boutique_draws_are_reproducible_nonempty_subsets_without_replacement():
    draws = set()
    for rep in range(1, 25):
        chosen = batch.pick_noise("random", "Y", rep, boutique=True)
        assert chosen == batch.pick_noise("random", "Y", rep, boutique=True)
        assert chosen and len(chosen) == len(set(chosen)) and set(chosen) <= set(BOUTIQUE)
        draws.add(tuple(sorted(chosen)))
    assert draws == {(BOUTIQUE[0],), (BOUTIQUE[1],), BOUTIQUE}


@pytest.mark.parametrize("boutique", [False, True])
def test_none_and_explicit_order_are_preserved(boutique):
    for mode in ("", "none"):
        assert batch.pick_noise(mode, "X", 1, boutique=boutique) == []
    assert batch.pick_noise("old_oomkill,failing_job", "X", 1, boutique=boutique) == list(reversed(BOUTIQUE))


@pytest.mark.parametrize("boutique", [False, True])
@pytest.mark.parametrize(
    "mode", ["unknown", "old_oomkill,old_oomkill", "failing_job,random", "none,failing_job"]
)
def test_invalid_or_duplicated_fixed_entries_are_rejected(boutique, mode):
    with pytest.raises(ValueError):
        batch.pick_noise(mode, "X", 1, boutique=boutique)


def test_rollout_is_lab_only_even_when_combined_with_a_supported_job():
    mode = "failing_job,unrelated_rollout"
    assert batch.pick_noise(mode, "X", 1) == ["failing_job", ROLLOUT]
    with pytest.raises(ValueError):
        batch.pick_noise(mode, "X", 1, boutique=True)


@pytest.fixture
def mixed(lab, monkeypatch):
    cases = [{"id": "X", "answer": {}}, {"id": "Y", "app": "boutique", "answer": {}}]
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: cases)
    return lab


@pytest.mark.parametrize(
    ("ids", "noise", "versioned"),
    [
        ("X", "random", False),
        ("X", ROLLOUT, False),
        ("Y", "none", False),
        ("X,Y", "none", False),
        ("Y", "old_oomkill", True),
        ("Y", "random", True),
        ("X,Y", "failing_job", True),
        ("X,Y", "random", True),
    ],
)
def test_only_new_boutique_noise_plans_get_an_ownership_revision(mixed, ids, noise, versioned):
    launch, journal, calls, _ = mixed
    assert launch("--scenarios", ids, "--noise", noise) == 0
    assert len(calls) == len(ids.split(","))
    plan = test_batch_plan.config(journal)["plan"]
    assert plan["noise"] == noise
    if versioned:
        assert plan[VERSION] == "owned-v1"
    else:
        assert VERSION not in plan


@pytest.mark.parametrize("noise", [ROLLOUT, "old_oomkill,unrelated_rollout"])
def test_incompatible_second_case_blocks_the_whole_batch_before_reservation(mixed, monkeypatch, noise):
    launch, journal, calls, _ = mixed
    monkeypatch.setattr(Journal, "reserve", lambda *_a, **_kw: pytest.fail("unexpected reservation"))
    with pytest.raises(SystemExit):
        launch("--scenarios", "X,Y", "--noise", noise)
    assert calls == [] and not list(journal.starts.glob("*.json"))


def test_mixed_batch_passes_each_pilot_its_own_repeat_and_application_draw(mixed, monkeypatch):
    received = []

    def fake(sid, out, max_steps, noise_ids, *_args, **_kwargs):
        received.append((sid, noise_ids))
        out.write_text('{"result":"synthetic"}', encoding="utf8")
        return {"scenario": sid, "noise": noise_ids, "exit": 0, "wall_s": 1, "tool_calls": 0}

    monkeypatch.setattr(batch, "run_one", fake)
    monkeypatch.setattr(
        sys, "argv", ["batch", "--tag", "unit", "--scenarios", "X,Y", "--repeats", "3", "--noise", "random"]
    )
    assert batch.main() == 0
    assert received == [
        (sid, batch.pick_noise("random", sid, rep, boutique=sid == "Y"))
        for rep in (1, 2, 3)
        for sid in ("X", "Y")
    ]


def _pilot_args(run, tmp_path, monkeypatch, mode):
    run.out = tmp_path / "synthetic.json"
    monkeypatch.setattr(sys, "argv", ["pilot", run.case["id"], "--noise", mode, "--out", str(run.out)])


@pytest.mark.parametrize(
    ("boutique", "mode"),
    [(True, "none"), (True, "random"), (True, "old_oomkill,failing_job"), (False, ROLLOUT)],
)
def test_direct_pilot_uses_the_same_selection_for_injection_and_reset(
    run, tmp_path, monkeypatch, boutique, mode
):
    if not boutique:
        run.case.pop("app")
    _pilot_args(run, tmp_path, monkeypatch, mode)
    fake = pilot.make_lifecycle()
    if not boutique:
        fake.ns = "lab"
    observed = []
    for name in ("inject", "reset"):
        original = getattr(fake, name)

        def capture(sc, log, noises, *, phase=name, handle=original):
            observed.append((phase, [item["id"] for item in noises]))
            return handle(sc, log, noises)

        monkeypatch.setattr(fake, name, capture)
    assert pilot.main() == 0
    expected = batch.pick_noise(mode, run.case["id"], 1, boutique=boutique)
    assert observed == [("inject", expected), ("reset", expected)]
    assert len(run.commands) == 1


@pytest.mark.parametrize("mode", [ROLLOUT, "failing_job,unrelated_rollout"])
def test_boutique_pilot_rejects_rollouts_before_cluster_access(run, tmp_path, monkeypatch, mode):
    _pilot_args(run, tmp_path, monkeypatch, mode)
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **_: pytest.fail("unexpected cluster setup"))
    with pytest.raises(SystemExit):
        pilot.main()
    assert not run.events and not run.commands and not run.out.exists()


def test_fixed_96_draw_compatibility_probe():
    catalog = batch.load_noises()
    incompatible = unchanged = 0
    for n in range(1, 33):
        for rep in range(1, 4):
            sid = f"S{n}"
            old = _legacy(sid, rep)
            new = batch.boutique_noise.choose("random", sid, rep, catalog, boutique=True)
            assert new and ROLLOUT not in new
            incompatible += ROLLOUT in old
            unchanged += old == new
    assert (incompatible, unchanged) == (72, 24)
