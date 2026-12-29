"""The only eligible hint is a response-bound named Pod lookup failure."""

from datetime import UTC

import pytest

from scripts import log_retry_receipts as r

h = r.h
pod = "checkout-sample"
cmd = ["logs", pod]
missing = 'error: error from server (NotFound): pods "checkout-sample" not found in namespace "boutique"'
sha = r.live.checksum


def sample(folder, arm, damage=""):
    obs = folder / "observed"
    wires = folder / "transport"
    obs.mkdir()
    wires.mkdir()
    for i in (1, 2, 3):
        if i in (1, 3):
            command = cmd if i == 1 else cmd + ["worker"]
            msg = r.rule.feedback(arm, True)
            text = (
                missing
                if damage != "wrong identity"
                else missing.replace(pod, "elsewhere")
            )
            record = {"absent": True, "detail": text, "reply": msg, "code": 1}
        else:
            command = ["pods"]
            obj = {
                "kind": "Pod",
                "metadata": {
                    "uid": "random",
                    "namespace": "boutique",
                    "name": pod if damage == "present" else "other",
                },
            }
            msg = h.encode(obj)
            h.put(
                obs / "01.json",
                {"args": {"command": "pods"}, "data": msg, "sha": sha(msg)},
            )
            record = {"digest": sha(msg)}
        h.put(
            folder / f"{i:02d}.json",
            {**record, "n": i, "op": " ".join(command), "at": i, "duration": 0.2},
        )
        wire = {
            "began": 2 * i,
            "encoded": 2 * i + 1,
            "command": command,
            "error": i != 2,
            "sha": sha(msg),
        }
        if damage == "wrong reply" and i == 3:
            wire["sha"] = sha("wrong")
        if damage == "wrong order" and i == 2:
            wire["began"] = 1
        if damage == "skipped wire" and i == 1:
            continue
        h.put(wires / f"{i:02d}.json", wire)


@pytest.mark.parametrize("arm", list("ABC"))
def test_aligned_control_preserves_call_numbers(tmp_path, arm):
    sample(tmp_path, arm)
    data = r.reconcile(tmp_path, arm)
    assert pod not in h.encode(data)
    assert "other" not in h.encode(data)
    result = r.summarize({**data, "seconds": 15, "timeout": False, "submitted": True})
    assert result["repeat"] == [[1, 1, 3, True]]
    assert result["first_after"] == "pods"
    assert result["switched"] == 1
    assert result["missing"] == [1, 3]
    assert result["billed"] == 3


def test_confirmed_names_reset_only_their_own_chain(tmp_path):
    sample(tmp_path, "B", "present")
    assert not r.rule.count_retries(r.reconcile(tmp_path, "B")["calls"])["repeat"]


@pytest.mark.parametrize(
    "damage", ["wrong reply", "wrong order", "wrong identity", "skipped wire"]
)
def test_rejects_transport_and_object_conflicts(tmp_path, damage):
    sample(tmp_path, "C", damage)
    with pytest.raises(ValueError):
        r.reconcile(tmp_path, "C")


def test_rejects_right_probe_in_wrong_arm(tmp_path):
    sample(tmp_path, "C")
    with pytest.raises(ValueError):
        r.reconcile(tmp_path, "B")


def test_an_error_after_the_budget_is_not_a_second_failure(tmp_path):
    sample(tmp_path, "B")
    h.put(
        tmp_path / "transport" / "04.json",
        {
            "began": 8,
            "encoded": 9,
            "command": cmd,
            "error": True,
            "sha": sha("Budget exhausted"),
        },
    )
    data = r.reconcile(tmp_path, "B")
    assert data["outside_budget"] == [4]
    assert len(data["calls"]) == 3


@pytest.mark.parametrize("delay,allowed", [(599, False), (600, True), (620, True)])
def test_timed_observation_requires_confirmed_injection(tmp_path, delay, allowed):
    lines = []
    from datetime import datetime, timedelta

    for i, p in enumerate(r.PHASES):
        t = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(
            seconds=delay if i >= r.PHASES.index("collect") else 0
        )
        lines.append(f"{t.isoformat()} {p}")
    (tmp_path / "status").write_text("\n".join(lines))
    if allowed:
        assert r.protocol(tmp_path) == {"wait": delay, "collections": 1}
    else:
        with pytest.raises(ValueError):
            r.protocol(tmp_path)
