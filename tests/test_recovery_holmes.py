"""Offline recording guards, without a Holmes install or optional dependencies."""

from pathlib import Path
from subprocess import DEVNULL, PIPE, STDOUT

import pytest

from scripts import recovery_holmes as lab

START = "2026-10-01T09:00:00Z"
END = "2026-10-01T11:00:00Z"
CURRENT = {"code": 0, "out": "BUSINESS_EXIT_2\n"}
PREVIOUS = {"code": 1, "out": "BUSINESS_EXIT_2\nerror\n"}
COMMAND = [
    "kubectl",
    "logs",
    "receipt-sample",
    "-n",
    "fixture",
    "--all-containers=true",
    "--timestamps=true",
    "--prefix=true",
]
OPTIONS = {
    "text": True,
    "timeout": 30,
    "check": False,
    "stdin": DEVNULL,
    "stdout": PIPE,
    "stderr": STDOUT,
}


@pytest.mark.parametrize("old_first", [False, True])
def test_consumes_each_recording_once_in_either_order(old_first):
    pages = {False: CURRENT, True: PREVIOUS}
    pending = pages.copy()
    process = lab._process(pending)
    for old in (old_first, not old_first):
        command = COMMAND + (["--previous"] if old else [])
        result = process.run(command, **OPTIONS)
        assert result.returncode == pages[old]["code"]
        assert result.stdout == pages[old]["out"]
        with pytest.raises(ValueError):
            process.run(command, **OPTIONS)
    assert not pending


@pytest.mark.parametrize(
    ("command", "changes"),
    [
        (["other", *COMMAND[1:]], {}),
        ([*COMMAND[:2], "other", *COMMAND[3:]], {}),
        ([*COMMAND[:4], "default", *COMMAND[5:]], {}),
        (COMMAND[:-1], {}),
        (COMMAND + ["--previous", "--previous"], {}),
        (COMMAND + ["--tail=1"], {}),
        (COMMAND, {"stderr": PIPE}),
        (COMMAND, {"stdin": None}),
        (COMMAND, {"check": 0}),
        (COMMAND, {"timeout": 31}),
        (COMMAND, {"shell": True}),
    ],
)
def test_unexpected_command_never_consumes_recording(command, changes):
    pending = {False: CURRENT, True: PREVIOUS}
    with pytest.raises(ValueError):
        lab._process(pending).run(command, **(OPTIONS | changes))
    assert pending == {False: CURRENT, True: PREVIOUS}


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"code": 0},
        {"out": ""},
        {"code": True, "out": ""},
        {"code": "0", "out": ""},
        {"code": 0, "out": b""},
        {"code": 0, "out": "", "err": ""},
    ],
)
def test_bad_recordings_rejected_before_loading(bad):
    for current, previous in ((bad, PREVIOUS), (CURRENT, bad)):
        with pytest.raises(ValueError, match="recording"):
            lab.replay(Path("unused"), current, previous, START, END)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        0,
        "2026-10-01",
        "2026-10-01 10:00:00Z",
        "2026-10-01T10:00:00.0Z",
        "2026-10-01T10:00:00+08:00",
        "2026-02-30T10:00:00Z",
        END + "\n",
    ],
)
def test_only_whole_utc_seconds(bad):
    with pytest.raises(ValueError):
        lab._instant(bad)
    assert lab._instant(END) == lab._instant("2026-10-01T11:00:00+00:00")


@pytest.mark.parametrize("end", [START, "2026-10-01T08:59:59Z"])
def test_nonpositive_window(end):
    with pytest.raises(ValueError, match="window"):
        lab.replay(Path("unused"), CURRENT, PREVIOUS, START, end)


def test_absent_pinned_source_cannot_run(tmp_path):
    with pytest.raises(ValueError, match="pinned source"):
        lab.replay(tmp_path, CURRENT, PREVIOUS, START, END)
