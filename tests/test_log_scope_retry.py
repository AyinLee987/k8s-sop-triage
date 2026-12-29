"""Historical server digest identity and local classroom controls remain distinct."""

import pytest

from scripts import log_scope_retry as x


def cmd(i, at=0, kind="logs", n=2, name=3, lines=-1):
    return [i, kind, n, i, name, 2, at, 50, lines, "outside", 1]


def test_prefix_bound():
    earlier = cmd(1)
    second = cmd(2, 61, n=3)
    assert x.notice([earlier], second[:7])["uncertain"]
    second[6] += 1
    assert x.notice([earlier], second[:7])["flags"]["both"]
    earlier[9] = "listed"
    assert x.notice([earlier], second[:7])["flags"] == {
        "all": True,
        "outside": False,
        "failed": True,
        "both": False,
    }
    earlier[8] = 0
    assert not x.notice([earlier], second[:7])["flags"]["failed"]
    assert x.notice([earlier], cmd(2, 62, n=3, name=5)[:7]) is None
    assert x.notice([earlier], cmd(2, 62, n=2)[:7]) is None
    assert x.notice([earlier, cmd(2, 205)], cmd(3, 215, n=3)[:7])["uncertain"]


def test_rechecks_and_siblings():
    prior = [cmd(1), cmd(2, 70, kind="pods"), cmd(3, 125, name=7, lines=12)]
    item = x.notice(prior, cmd(4, 260, n=3)[:7])
    assert item["table_read"] and item["same_target"] and item["alternate_ready"]
    assert not x.notice(prior, cmd(4, 183, n=3)[:7])["alternate_ready"]


def test_contrast_needs_both_server_receipts():
    a = {"digest": "abc", "lines": 9, "bytes": 90}
    assert x.contrast(a, {}) == "unknown"
    assert x.contrast(a, a) == "same"
    assert x.contrast(a, dict(a, digest="xyz")) == "different_equal_rows"
    with pytest.raises(ValueError):
        x.contrast(a, dict(a, lines=8))


def test_paired_output():
    data = x.h.get(x.DOC)
    assert (
        x.h.digest(data)
        == "431b64e8dadba99850cc33fa3f57723d91016aa7cda1ac506a637d97b59453b1"
    )
    stats = x.summary(data)
    view = stats["history"]
    assert len(stats["details"]) == 43 and view["uncertain"] == 0
    assert (view["same"], view["fewer"], view["unknown"]) == (7, 29, 7)
    for key in ("outside", "failed", "both"):
        assert view[key + "_no_summary"] == 7 and view[key + "_nonempty"] == 0
    assert stats["first"] == {"FL06_sol": 30, "FV04_sol": 26, "FV08_sol": 27}
    assert (
        view["alternate_ready"],
        view["table_read"],
        view["same_target"],
        view["full"],
    ) == (6, 0, 0, 1)
    sample = stats["snapshots"]
    assert (sample["absent_names"], sample["absent"], sample["absent_ok"]) == (6, 8, 0)
    assert sample["narrow_ok"] == sample["repair_nonempty"] == 32


def test_missing_pod_and_bad_container_return_same_message():
    source = {
        "namespace": "ns",
        "resources": {
            "pods": [
                {
                    "metadata": {"name": "live"},
                    "spec": {"containers": [{"name": "current"}]},
                }
            ]
        },
        "logs": {"live current": "value"},
    }

    def read(arg):
        return x.events.query.query(source, {"command": "logs " + arg})

    assert (
        read("live absent-control")
        == read("gone")
        == read("gone current")
        == (False, x.events.query._MISSING)
    )
    assert read("live current") == (True, "value")
