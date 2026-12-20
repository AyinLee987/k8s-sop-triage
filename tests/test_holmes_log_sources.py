"""The pinned reader is fed only exact, synthetic recordings, never a subprocess capability."""

from types import SimpleNamespace

import holmes_log_sources as study
import pytest


@pytest.mark.parametrize("previous", [False, True])
@pytest.mark.parametrize("damage", [None, "pod", "context", "namespace", "output", "timestamps", "shell"])
def test_accept_only_the_exact_recorded_holmes_request(previous, damage):
    pages = {True: object(), False: object()}
    runner = study.process_interface(pages)
    argv = [
        "kubectl",
        "logs",
        study.lab.POD,
        "-n",
        study.lab.NS,
        "--all-containers=true",
        "--timestamps=true",
        "--prefix=true",
    ]
    if previous:
        argv.append("--previous")
    opts = {
        "text": True,
        "timeout": 30,
        "check": False,
        "stdin": runner.DEVNULL,
        "stdout": runner.PIPE,
        "stderr": runner.STDOUT,
    }
    if damage is None:
        assert runner.run(argv, **opts) is pages[previous]
        return
    if damage == "pod":
        argv[2] = "another"
    elif damage == "namespace":
        argv[4] = "elsewhere"
    elif damage == "context":
        argv.extend(["--context", "other"])
    elif damage == "timestamps":
        argv.remove("--timestamps=true")
    elif damage == "output":
        opts["stderr"] = runner.PIPE
    elif damage == "shell":
        opts["shell"] = True
    with pytest.raises(ValueError):
        runner.run(argv, **opts)


def test_comparisons_do_not_drop_status_parameters_or_other_metadata():
    response = SimpleNamespace(data="same", return_code=0, status="no_data", params={"limit": 10})
    for field, value in (
        ("return_code", 1),
        ("status", "error"),
        ("params", {"limit": 11}),
        ("error", "failed"),
    ):
        other = SimpleNamespace(**{**vars(response), field: value})
        assert study.display(response) != study.display(other)


def test_digest_mismatch_stops_before_compiling_or_importing_source(tmp_path):
    root = tmp_path / "holmes" / "plugins" / "toolsets"
    root.mkdir(parents=True)
    (root / "utils.py").write_text("raise AssertionError()", encoding="utf-8")
    with pytest.raises(ValueError, match="digest"):
        study.recorded_fetch(tmp_path, None)
