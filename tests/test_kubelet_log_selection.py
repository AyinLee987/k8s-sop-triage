"""Synthetic ID lookup contract. Real selector execution requires the separately pinned Go source."""

from hashlib import sha256

import pytest

from scripts import kubelet_log_selection as lab


def test_extract_rejects_mutations_and_ignores_other_go_declarations(monkeypatch):
    fn = b"func (kl *Kubelet) validateContainerLogStatus() {\n}\n"
    mock = b"package kubelet\n" + fn + b"func unrelated() {}\n"
    with pytest.raises(ValueError):
        lab.extract(mock)
    monkeypatch.setattr(lab, "_HASH", sha256(mock).hexdigest())
    assert lab.extract(mock) == fn
    with pytest.raises(ValueError):
        lab.extract(mock + b"\n")
    monkeypatch.setattr(lab, "_HASH", sha256(mock + fn).hexdigest())
    with pytest.raises(ValueError):
        lab.extract(mock + fn)


def test_only_one_scenario_needs_a_change_between_the_two_reads():
    states = lab.snapshots()
    assert states.keys() == lab.EXPECTED.keys()
    assert {k for k, (first, second) in states.items() if first != second} == {"cross_restart"}
    assert states["waiting"][0]["State"]["Waiting"]["Reason"] == "CrashLoopBackOff"
    assert states["empty_id"][0]["State"]["Terminated"]["ContainerID"] == ""
    assert states["cross_restart"][0] == states["first_boot"][0]
    assert states["cross_restart"][1] == states["running"][1]


def test_failed_queries_do_not_form_an_alias():
    shared = {name for name, (a, b) in lab.EXPECTED.items() if a and a == b}
    assert shared == {"waiting", "empty_id", "cross_restart"}
    assert lab.EXPECTED["pending"] == ["", ""]
    assert lab.EXPECTED["first_boot"] == [lab.A, ""]
    assert lab.EXPECTED["terminated"] == lab.EXPECTED["running"] == [lab.B, lab.A]
