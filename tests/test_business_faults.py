"""Offline checks. Real-service tests run via experiments.business.lab verify."""
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from experiments.business import lab, upstream


def _result(case):
    ok = case == "B00"
    return SimpleNamespace(
        stage="done", status="ok" if ok else "violation", http_status=200, reason="",
        checks={"cart_contents": "pass", "display_total": "pass", "cart_cleared": "pass" if ok else "fail"},
    )


def _flow(case):
    def cart(size):
        return {"method": "cartservice.GetCart", "session": 30, "lines": size, "status": "OK"}

    events = [cart(0), {"method": "cartservice.AddItem", "session": 30, "status": "OK"},
              cart(1), cart(1), {"method": "paymentservice.Charge", "status": "OK"}]
    if case != "B01":
        events.append({"method": "cartservice.EmptyCart", "session": 40 if case == "B02" else 30,
                       "status": "FailedPrecondition" if case == "B03" else "OK"})
    return events + [{"method": "emailservice.SendOrderConfirmation", "status": "OK"}, cart(0 if case == "B00" else 1)]


@pytest.mark.parametrize("case", lab.CASES)
def test_matching_symptom_cannot_substitute_for_rpc_signature(case):
    evidence = lab._evidence(_flow(case))
    lab._verify(case, _result(case), evidence)
    for other in lab.CASES.keys() - {case}:
        with pytest.raises(RuntimeError):
            lab._verify(other, _result(other), evidence)


def test_incomplete_page_or_transport_does_not_count_as_injection():
    ok = _result("B03")
    ok.status, ok.http_status = "unknown", None
    with pytest.raises(RuntimeError, match="observation"):
        lab._verify("B03", ok, lab._evidence(_flow("B03")))


def test_evidence_uses_fresh_aliases_and_drops_unreviewed_fields():
    records = _flow("B02")
    records[2].update(raw="never-export", timestamp="never-export")
    safe = lab._evidence(records)
    assert [e["session"] for e in safe if "session" in e] == [1, 1, 1, 1, 2, 1]
    assert "never-export" not in json.dumps(safe)
    records[0]["session"] = "user-id"
    with pytest.raises(ValueError):
        lab._evidence(records)


def test_anonymous_export_controls_and_recovery(tmp_path, monkeypatch):
    path = tmp_path / "control"
    events = tmp_path / "events"
    events.touch()
    seen = []

    def fake(url, *, sandbox):
        assert sandbox is True
        case = "B00"
        if path.exists():
            key, start = path.read_text().split()
            case = key if int(start) > 940 else "B00"
        seen.append(case)
        with events.open("a") as stream:
            stream.writelines(json.dumps(x) + "\n" for x in _flow(case))
        return _result(case)

    monkeypatch.setattr(lab, "run_once", fake)
    monkeypatch.setattr(lab, "time", SimpleNamespace(time=lambda: 1000))
    tasks = lab.exercise("fixture", path, events)
    assert not path.exists()
    assert len(seen) == 13 and seen[0] == "B00" and seen[-2:] == ["B00", "B00"]
    assert set(seen[1:11:2]) == set(lab.CASES) and seen[2:11:2] == ["B00"] * 5

    out = tmp_path / "run"
    lab.export(tasks, out)
    truth = json.loads((out / "private/answers.json").read_text(encoding="utf-8"))["answers"]
    assert set(truth) == {p.name for p in (out / "tasks").iterdir()}
    assert {x["case"] for x in truth.values()} == set(lab.CASES)
    for task_id in truth:
        assert re.fullmatch("[a-f0-9]{24}", task_id)
        content = (out / "tasks" / task_id / "task.json").read_text(encoding="utf-8")
        assert all(key not in content for key in [*lab.CASES, "diagnosis", "mechanism", "object"])
        assert json.loads(content) == tasks[truth[task_id]["case"]]
    with pytest.raises(FileExistsError):
        lab.export(tasks, out)
    with pytest.raises(ValueError):
        lab.export({"B00": tasks["B00"]}, tmp_path / "partial")


def test_probe_exception_disarms_and_existing_control_is_never_overwritten(tmp_path, monkeypatch):
    control, events = tmp_path / "active", tmp_path / "rpc"
    events.touch()

    def fail_on_fault(url, *, sandbox):
        if control.exists():
            raise TimeoutError
        with events.open("a") as stream:
            stream.writelines(json.dumps(x) + "\n" for x in _flow("B00"))
        return _result("B00")

    monkeypatch.setattr(lab, "run_once", fail_on_fault)
    with pytest.raises(TimeoutError):
        lab.exercise("fixture", control, events)
    assert not control.exists()
    control.write_text("existing")
    with pytest.raises(FileExistsError):
        lab.exercise("fixture", control, events)
    assert control.read_text() == "existing"


def test_materialization_checks_hash_and_patch_uniqueness(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"old")
    monkeypatch.setattr(upstream, "LOCK", {"source": sha256(b"old").hexdigest()})
    dest = tmp_path / "out"
    upstream._copy("source", dest, tmp_path)
    upstream._replace(dest / "source", "old", "new")
    assert (dest / "source").read_bytes() == b"new" and path.read_bytes() == b"old"
    path.write_bytes(b"old old")
    with pytest.raises(ValueError, match="SHA-256"):
        upstream._copy("source", dest, tmp_path)
    with pytest.raises(ValueError, match="one patch"):
        upstream._replace(path, "old", "new")
    with pytest.raises(FileExistsError):
        upstream.prepare(dest, tmp_path)


def test_manifest_is_relative_and_version_pinned():
    assert re.fullmatch(r"[0-9a-f]{40}", upstream.REVISION)
    for name, digest in upstream.LOCK.items():
        assert not Path(name).is_absolute() and ".." not in Path(name).parts
        assert name.startswith(("src/checkoutservice/", "src/frontend/", "src/cartservice/src/"))
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
