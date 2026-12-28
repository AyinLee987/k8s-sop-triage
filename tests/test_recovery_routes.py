from copy import deepcopy

import pytest

from scripts import recovery_logs_trial as rec
from scripts import recovery_routes as lab


def test_regression():
    report = rec.get(lab.LEDGER)
    r = lab.summary(report)
    assert r["transition"] == {"choice": None, "checked": False}
    assert r["coverage"]["server"]["omitted"] == 4
    assert r["coverage"]["preselect"]["isolated"] == 4
    assert r["coverage"]["preselect"]["extra"] == 4
    assert not r["coverage"]["preselect"]["omitted"]
    assert r["coverage"]["all"]["extra"] == 8
    for mode, shown, logs, states in zip(
        lab.MODES, (1, 3, 3, 3), (6, 6, 6, 8), (0, 0, 6, 6), strict=True
    ):
        x = r["delivery"][mode]
        assert x["current_retained"] == x["delivered"] == 3
        assert (x["shown"], x["log_calls"], x["state_calls"]) == (shown, logs, states)
        assert x["gained"] == shown - 1 and not x["lost"]
    for name in ("main", "reverse"):
        tight = report["two_lines"][name]
        assert (
            tight["retry"]["action"] == tight["preselect"]["action"] == "would_displace"
        )
        assert tight["retry"]["current_retained"] and not tight["retry"]["shown"]
        assert (
            not tight["preselect"]["current_retained"]
            and tight["preselect"]["shown"] == 1
        )


def test_selection_never_needs_a_future_exit_code():
    for owner in ("server", "log-shipper", None):
        for failed in (False, True):
            assert lab.target("preselect", owner, failed) == owner
            assert lab.target("retry", owner, failed) == (owner if failed else None)
            assert lab.target("all", owner, failed) is None
            assert lab.target("server", owner, failed) == "server"
    with pytest.raises(ValueError):
        lab.target("unknown", None)
    with pytest.raises(ValueError):
        lab.target("retry", "server", 1)


@pytest.mark.parametrize(
    "fault",
    [
        "permission",
        "timeout",
        "mixed",
        "prefix",
        "wrong",
        "partial",
        "empty",
        "unknown",
        "missing",
        "swapped",
        "too_big",
        "false",
    ],
)
def test_nonzero_and_bad_recordings(fault):
    page = rec.get(rec.LEDGER)[0]["records"]["recovered"]["pages"]["history"]
    assert lab.page_for(page, "server") == {"code": 0, "out": page["out"]}
    if fault == "permission":
        page.update(err="forbidden", code=1)
    if fault == "timeout":
        page["code"] = None
    if fault == "mixed":
        page["out"] += "Error from server\n"
    if fault == "prefix":
        page["out"] = page["out"].replace("receipt-sample", "elsewhere")
    if fault == "wrong":
        page["out"] = page["out"].replace("/server", "/log-shipper")
    if fault == "partial":
        page["out"] = page["out"].rstrip()
    if fault == "empty":
        page["out"] = ""
    if fault == "unknown":
        page["err"] = "unknown warning"
    if fault == "missing":
        del page["err"]
    if fault == "swapped":
        page["out"], page["err"] = page["err"], page["out"]
    if fault == "too_big":
        page["out"] *= 100
    if fault == "false":
        page["code"] = False
    assert lab.page_for(page, "server") is None


def test_body_retention_not_fooled_by_metadata_or_repeats():
    sep = "\n" + "=" * 80 + "\nLOG QUERY METADATA\n"
    assert not lab.preserves("a\nb" + sep, "b" + sep + "a")
    assert not lab.preserves("a\na" + sep, "a" + sep)
    assert lab.preserves("a\nb" + sep, "a\nb\nc" + sep)
    with pytest.raises(ValueError):
        lab.shown("b")


@pytest.mark.parametrize("bad", ["uid", "read"])
def test_rejected_supplement_never_borrows_baseline(monkeypatch, bad):
    b = rec.get(rec.LEDGER)[0]
    row = b["records"]["recovered"]
    if bad == "read":
        row["pages"]["history"]["code"] = 1

    def mock(source, current, previous, start, end, *, limit):
        return row["display"], "original\n" + "=" * 80 + "\nLOG QUERY METADATA"

    monkeypatch.setattr(lab, "replay_display", mock)
    decisions = lab.compare(b, {"choice": "server", "checked": bad != "uid"}, None)
    assert decisions["retry"]["action"] == "unavailable"
    assert decisions["retry"]["current_retained"]
    assert not decisions["preselect"]["delivered"]


@pytest.mark.parametrize(
    "edit",
    [
        {"log_calls": 99},
        {"state_calls": 99},
        {"selected": None},
        {"shown": 2},
        {"delivered": "?"},
    ],
)
def test_check_public_tally(edit):
    r = deepcopy(rec.get(lab.LEDGER))
    r["delivery"]["main"]["preselect"].update(edit)
    with pytest.raises(ValueError):
        lab.summary(r)
